"""Submits the runs to Slurm over SSH and follows them, with the portal's own key.

`manage.py process_jobs` calls process_jobs() every minute. A launched run waits
until the cluster takes it, so an outage delays a run instead of failing it.
Runs, applications and clusters come from the portal's records service, whichever it is;
the files must be on this server. Queue, size and time are those of the run, within the
limits of the queue; #SBATCH lines among a deployment's module commands take precedence.
An application that needs srun or mpirun has it in its executable path.

settings.SSH_JOB_SUBMISSION = {'SSH_KEY_PATH': ...}; the cluster must be in known_hosts.
"""
import contextlib
import fcntl
import logging
import os
import re
import shlex
import subprocess
import tempfile
import time
from urllib.parse import unquote, urlparse

from airavata.model.application.io.ttypes import DataType
from airavata.model.status.ttypes import ExperimentState
from django.conf import settings
from django.db import transaction

from airavata_django_portal_sdk import services

from .models import Job

log = logging.getLogger(__name__)

KEY_RETRY_SECONDS = 3600  # repeated refused logins can get the server blocked
STDOUT, STDERR = 'stdout.txt', 'stderr.txt'
RESERVED_NAMES = {'submit.sh', '.started', STDOUT, STDERR}

_TRY_LATER = re.compile(
    r'timed out|Unable to contact|Connection|temporarily|not responding|down|SubmitJob|Unable to open file'
    r'|Zero Bytes|standby', re.I)
_RUNNING_STATES = {'PENDING': 'LAUNCHED', 'REQUEUED': 'LAUNCHED', 'SUSPENDED': 'LAUNCHED',
                   'CONFIGURING': 'LAUNCHED', 'RUNNING': 'EXECUTING', 'COMPLETING': 'EXECUTING'}


def _state_file(name):
    folder = os.path.join(settings.GATEWAY_DATA_STORE_DIR, '.jobsub')
    os.makedirs(folder, exist_ok=True)
    return os.path.join(folder, name)


class ClusterUnavailable(Exception):
    """The cluster cannot take or report a job now; try again later."""


def _run(command, timeout):
    try:
        return subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, text=True, errors='replace',
                              timeout=timeout)
    except subprocess.TimeoutExpired:
        raise ClusterUnavailable('The cluster did not answer in time')


class Cluster:
    def __init__(self, target):
        self.target = target
        self.options = ['-i', settings.SSH_JOB_SUBMISSION['SSH_KEY_PATH'], '-o', 'BatchMode=yes',
                        '-o', 'ConnectTimeout=15', '-o', 'StrictHostKeyChecking=yes',
                        '-o', 'LogLevel=ERROR']  # without the banner, which could look like an error
        self.key_refused_file = _state_file('key-refused-' + target)

    def run(self, command):
        """Run a command there. A login that swallows commands counts as unavailable."""
        if (os.path.exists(self.key_refused_file)
                and time.time() - os.path.getmtime(self.key_refused_file) < KEY_RETRY_SECONDS):
            raise ClusterUnavailable("The cluster refused the portal's SSH key")
        result = _run(['ssh', '-T'] + self.options
                      + [self.target, 'echo PORTAL-BEGIN; ' + command], 120)
        if 'Permission denied' in result.stderr and result.returncode == 255:
            with open(self.key_refused_file, 'w'):  # its time counts
                pass
            raise ClusterUnavailable("The cluster refused the portal's SSH key")
        if result.returncode == 255 or 'PORTAL-BEGIN\n' not in result.stdout:
            raise ClusterUnavailable('The cluster login does not work now: {}'.format(
                result.stderr.strip()[-300:] or 'no message'))
        result.stdout = result.stdout.split('PORTAL-BEGIN\n', 1)[1]
        return result

    def copy(self, sources, destination):
        result = _run(['scp', '-p'] + self.options + sources + [destination], 3600)
        if result.returncode != 0:
            raise ClusterUnavailable('Copying files failed: {}'.format(result.stderr.strip()[-300:]))

    def find(self, job):
        """(job ID, state, exit code) of the run's newest job, or None."""
        which = '-j ' + job.job_id if job.job_id else '-S now-30days --name=' + shlex.quote(job.experiment_id)
        result = self.run('sacct -X -n -P -o JobID,State,ExitCode ' + which)
        if result.returncode != 0:
            raise ClusterUnavailable('sacct failed: {}'.format(result.stderr.strip()[-300:]))
        jobs = [line.split('|') for line in result.stdout.split('\n') if re.match(r'\d+\|', line)]
        return jobs[-1] if jobs else None


# --- Launching, in the web request ---

class Jobsub(services.Jobsub):

    def launch(self, authzToken, airavataExperimentId, gatewayId):
        records = services.get('records')
        experiment = _own_experiment(records, authzToken, airavataExperimentId)
        if experiment.experimentStatus[0].state != ExperimentState.CREATED:
            raise services.Refused('This run is already launched')
        job = _prepare(records, authzToken, experiment)
        with transaction.atomic():
            _, created = Job.objects.get_or_create(experiment_id=airavataExperimentId, defaults=job)
            if not created:
                raise services.Refused('This run is already launched')
            records.recordJob(airavataExperimentId, 'VALIDATED')

    def cancel(self, authzToken, airavataExperimentId, gatewayId):
        records = services.get('records')
        _own_experiment(records, authzToken, airavataExperimentId)
        with transaction.atomic():
            job = Job.objects.select_for_update().filter(experiment_id=airavataExperimentId, is_open=True).first()
            if job:
                job.cancel_requested = True
                job.save()
                records.recordJob(airavataExperimentId, 'CANCELING', job.job_id)


def _own_experiment(records, token, experiment_id):
    experiment = records.getExperiment(token, experiment_id)
    if experiment.userName != token.claimsMap.get('userName'):
        raise services.Refused('Only its owner can launch or cancel a run')
    return experiment


def _prepare(records, token, experiment):
    """The fields of the Job."""
    choice = experiment.userConfigurationData
    host_id = choice.computationalResourceScheduling.resourceHostId
    interface = records.getApplicationInterface(token, experiment.executionId)
    profile = records.getGroupResourceProfile(token, choice.groupResourceProfileId)
    account = next((p for p in profile.computePreferences or [] if p.computeResourceId == host_id
                    and p.loginUserName), None)
    deployment = next((
        d for module in interface.applicationModules or []
        for d in records.getApplicationDeploymentsForAppModuleAndGroupResourceProfile(
            token, module, choice.groupResourceProfileId) if d.computeHostId == host_id), None)
    if not account or not deployment:
        raise services.Refused('The application is not available on this cluster')
    # Both names become part of shell commands
    if (not re.fullmatch(r'\w[\w.,:-]*', experiment.experimentId)
            or not re.fullmatch(r'\w[\w.@+-]*', experiment.userName)):
        raise services.Refused('Unsupported characters in the run ID or username')
    cluster = records.getComputeResource(token, host_id)
    remote = '{}/{}/{}'.format(account.scratchLocation.rstrip('/'), experiment.userName, experiment.experimentId)
    inputs = _inputs(interface, experiment)
    files = _files(records, token, inputs)
    options = _resources(cluster, account, choice.computationalResourceScheduling)
    return {
        'folder': choice.experimentDataDir, 'files': list(files.values()), 'outputs': _outputs(interface),
        'target': '{}@{}'.format(account.loginUserName, cluster.hostName), 'remote_folder': remote,
        'script': _job_script(experiment, deployment, remote, options, _arguments(inputs, files))}


def _inputs(interface, experiment):
    """The application says what its inputs are; only their values come from the user."""
    values = {i.name: i.value for i in experiment.experimentInputs or []}
    inputs = sorted(interface.applicationInputs or [], key=lambda i: i.inputOrder or 0)
    for item in inputs:
        if not item.isReadOnly:
            item.value = values.get(item.name)
    missing = [i.name for i in inputs if i.isRequired and not i.value]
    if missing:
        raise services.Refused('Inputs are missing: {}'.format(', '.join(missing)))
    return inputs


def _is_file(item):
    return item.type in (DataType.URI, DataType.URI_COLLECTION)


def _files(records, token, inputs):
    """{address of an input file: its path}. The job gets them all in one folder."""
    files = {}
    for uri in [uri for i in inputs if _is_file(i) for uri in (i.value or '').split(',') if uri]:
        files[uri] = unquote(urlparse(records.getDataProduct(token, uri).replicaLocations[0].filePath).path)
    names = [os.path.basename(path) for path in files.values()]
    for name, path in zip(names, files.values()):
        if not os.path.isfile(path):
            raise services.Refused('The input file {} does not exist'.format(name))
        if name.startswith('-') or name in RESERVED_NAMES:  # with "-" the application would take it for an option
            raise services.Refused('An input file cannot have the name {}'.format(name))
        if names.count(name) > 1:
            raise services.Refused('Two input files have the name {}'.format(name))
    return files


def _arguments(inputs, files):
    arguments = []
    for item in inputs:
        if not item.requiredToAddedToCommandLine or not item.value:
            continue
        words = [os.path.basename(files[uri]) for uri in item.value.split(',') if uri] if _is_file(item) \
            else item.value.split()
        # The user chooses the value: quote each word so the shell runs none of it
        arguments += [shlex.quote(word) for word in (item.applicationArgument or '').split() + words]
    return arguments


def _outputs(interface):
    outputs = []
    for item in interface.applicationOutputs or []:
        pattern = {DataType.STDOUT: STDOUT, DataType.STDERR: STDERR}.get(item.type, item.value) or ''
        # The shell of the cluster expands * and ?
        if not re.fullmatch(r'[\w*?][\w.,+=*?/-]*', pattern) or '..' in pattern.split('/'):
            raise services.Refused('Output {} of the application lacks the name of its file'.format(item.name))
        outputs.append([item.name, pattern, bool(item.isRequired)])
    return outputs


def _resources(cluster, account, choice):
    queue = next((q for q in cluster.batchQueues or [] if q.queueName == choice.queueName), None)
    if not queue:
        raise services.Refused('The cluster has no queue {}'.format(choice.queueName))
    options = ['partition=' + queue.queueName]
    if account.allocationProjectNumber:
        options.append('account=' + account.allocationProjectNumber)
    if account.qualityOfService:
        options.append('qos=' + account.qualityOfService)
    for option, value, most in (('nodes', choice.nodeCount, queue.maxNodes),
                                ('ntasks', choice.totalCPUCount, queue.maxProcessors),
                                ('time', choice.wallTimeLimit, queue.maxRunTime),
                                ('mem', choice.totalPhysicalMemory, queue.maxMemory)):
        if value and value > 0:
            if most and value > most:
                raise services.Refused('Queue {} allows at most {}={}'.format(queue.queueName, option, most))
            options.append('{}={}'.format(option, value))
    return options


def _job_script(experiment, deployment, remote, options, arguments):
    def commands(values):
        return [c.command for c in sorted(values or [], key=lambda c: c.commandOrder or 0)]

    emails = [e for e in experiment.emailAddresses or [] if re.fullmatch(r'[\w.+-]+@[\w.-]+', e)]
    if experiment.enableEmailNotification and emails:
        options = options + ['mail-user=' + ','.join(emails), 'mail-type=END,FAIL']
    modules, before = commands(deployment.moduleLoadCmds), commands(deployment.preJobCommands)
    # No empty entry in a path: it would mean the job's folder, where the user's files are
    exports = ['{}="{}"'.format(v.name, v.value) for v in deployment.setEnvironment or []]
    exports += ['{0}={1}${{{0}:+:${0}}}'.format(v.name, v.value) for v in deployment.libPrependPaths or []]
    exports += ['{0}=${{{0}:+${0}:}}{1}'.format(v.name, v.value) for v in deployment.libAppendPaths or []]
    return '\n'.join([
        '#!/bin/bash',
        *['#SBATCH --' + option for option in options],
        *[c for c in modules + before if c.startswith('#SBATCH')],  # Slurm reads options only before the first command
        '#SBATCH --job-name=' + experiment.experimentId,
        '#SBATCH --output={}/{}'.format(remote, STDOUT),
        '#SBATCH --error={}/{}'.format(remote, STDERR),
        # Run once, even if Slurm gets the job again after a lost answer
        '#SBATCH --dependency=singleton',
        '#SBATCH --open-mode=append',
        '',
        'mkdir {0}/.started 2>/dev/null && echo "$SLURM_JOB_ID" > {0}/.started/job'.format(remote),
        '[ "$(cat {0}/.started/job)" = "$SLURM_JOB_ID" ] || exit "$(cat {0}/.started/code || echo 1)"'.format(remote),
        '',
        *['export ' + export for export in exports],
        *[c for c in modules if not c.startswith('#SBATCH')],
        'cd {} || exit 1'.format(remote),
        *[c for c in before if not c.startswith('#SBATCH')],
        ' '.join([deployment.executablePath] + arguments),
        'code=$?',
        'echo $code > {}/.started/code'.format(remote),
        *commands(deployment.postJobCommands),
        'exit $code',
    ]) + '\n'


# --- Following, in process_jobs ---

def _report(job, state, error='', ended=False, outputs=None):
    with transaction.atomic():
        # The user may ask to cancel meanwhile
        job.cancel_requested = Job.objects.select_for_update().get(pk=job.pk).cancel_requested
        job.is_open = not ended
        job.save()
        services.get('records').recordJob(
            job.experiment_id, 'CANCELING' if job.cancel_requested and not ended else state, job.job_id, error, outputs)


def _submit(cluster, job):
    # An earlier attempt may have submitted the job and lost the answer
    found = cluster.find(job)
    if not found:
        remote = shlex.quote(job.remote_folder)
        if not job.tried:  # else a job may be using the files
            lost = [os.path.basename(path) for path in job.files if not os.path.isfile(path)]
            if lost:
                _report(job, 'FAILED', 'Deleted before the job was sent: {}'.format(', '.join(lost)), ended=True)
                return
            made = cluster.run('mkdir -p ' + remote)
            if made.returncode != 0:
                raise ClusterUnavailable('Creating the job folder failed: {}'.format(made.stderr.strip()[-300:]))
            if job.files:
                cluster.copy(job.files, '{}:{}/'.format(job.target, job.remote_folder))
            with tempfile.NamedTemporaryFile('w') as script:
                script.write(job.script)
                script.flush()
                cluster.copy([script.name], '{}:{}/submit.sh'.format(job.target, job.remote_folder))
            Job.objects.filter(pk=job.pk).update(tried=True)
            job.tried = True
        result = cluster.run('sbatch {}/submit.sh'.format(remote))
        if result.returncode != 0:
            message = result.stderr.strip()
            if _TRY_LATER.search(message):
                raise ClusterUnavailable(message[-300:])
            _report(job, 'FAILED', 'Slurm refused the job: {}'.format(message), ended=True)
            return
        number = re.search(r'\b(\d+)\s*$', result.stdout.strip())
        if not number:
            raise ClusterUnavailable('sbatch gave no job number')
        found = [number.group(1)]
    job.job_id = found[0]
    _report(job, 'LAUNCHED')


def _fetch_outputs(cluster, job):
    """Copies the outputs into the run's folder. Returns {output name: [paths]}."""
    patterns = [pattern for _, pattern, _ in job.outputs] + [STDOUT, STDERR]
    listing = cluster.run('cd {} && {{ {} }}'.format(shlex.quote(job.remote_folder), ' '.join(
        'for f in {}; do [ -f "$f" ] && printf "{} %s\\0" "$f"; done;'.format(pattern, number)
        for number, pattern in enumerate(patterns)) + ' true;'))
    if listing.returncode != 0:
        raise ClusterUnavailable('The job folder cannot be read: {}'.format(listing.stderr.strip()[-300:]))
    # Other names could be taken for something else by the shell there
    found = [m.groups() for m in (re.fullmatch(r'(\d+) (\w[\w.,+=@:/-]*)', line) for line in listing.stdout.split('\0'))
             if m and '..' not in m[2].split('/')]
    for part in sorted({os.path.dirname(file) for _, file in found}):
        folder = os.path.join(job.folder, part)
        try:
            os.makedirs(folder, exist_ok=True)
        except OSError as e:  # such as a file with the folder's name
            raise ClusterUnavailable('{}: {}.'.format(part, e.strerror))
        cluster.copy(['{}:{}/{}'.format(job.target, job.remote_folder, file)
                      for file in sorted({file for _, file in found}) if os.path.dirname(file) == part], folder)
    return {name: [os.path.join(job.folder, file) for n, file in found if int(n) == number]
            for number, (name, _, _) in enumerate(job.outputs)}


def _follow(cluster, job):
    found = cluster.find(job)
    if not found:
        if job.cancel_requested:
            _report(job, 'CANCELED', ended=True)
        else:
            _report(job, 'LAUNCHED', 'Slurm does not list the job now, will retry')
        return
    state = found[1].split()[0]
    if state in _RUNNING_STATES:
        _report(job, _RUNNING_STATES[state])
        return
    try:
        outputs = _fetch_outputs(cluster, job)
    except ClusterUnavailable as e:
        message = 'The results could not be copied: {}'.format(e)
        if job.cancel_requested:
            _report(job, 'CANCELED', message, ended=True)
        else:
            _report(job, 'EXECUTING', message + ' Will retry.')
        return
    lacking = [name for name, _, required in job.outputs if required and not outputs[name]]
    if state == 'CANCELLED':
        _report(job, 'CANCELED', 'The job was cancelled', True, outputs)
    elif state != 'COMPLETED':
        _report(job, 'FAILED', 'Slurm ended the job: {} (exit code {})'.format(state, found[2]), True, outputs)
    elif lacking:
        _report(job, 'FAILED', 'The job finished without: {}'.format(', '.join(lacking)), True, outputs)
    else:
        _report(job, 'COMPLETED', '', True, outputs)


def _cancel(cluster, job):
    """Whether the run is dealt with; otherwise it is followed as usual."""
    if job.tried:  # by name: Slurm may hold a job, or a second one, that sacct does not list yet
        result = cluster.run('scancel --name=' + shlex.quote(job.experiment_id))
        if result.returncode != 0 and _TRY_LATER.search(result.stderr):
            raise ClusterUnavailable('scancel failed: {}'.format(result.stderr.strip()[-300:]))
    if not job.job_id:
        try:
            found = cluster.find(job)
        except ClusterUnavailable:
            if job.tried:
                raise
            found = None
        if not found:
            _report(job, 'CANCELED', ended=True)
            return True
        job.job_id = found[0]
        _report(job, 'CANCELING')
    return False  # Slurm tells whether it was cancelled or had ended


def _process(job):
    cluster = Cluster(job.target)
    if job.cancel_requested and _cancel(cluster, job):
        return
    if job.job_id:
        _follow(cluster, job)
        return
    try:
        _submit(cluster, job)
    except ClusterUnavailable as e:
        _report(job, 'VALIDATED', 'Waiting for the cluster, will retry: {}'.format(e))


@contextlib.contextmanager
def _lock(job):
    """Yields whether no other pass works on the job; ends with the process, even after a crash."""
    with open(_state_file('lock'), 'a') as f:
        try:
            fcntl.lockf(f, fcntl.LOCK_EX | fcntl.LOCK_NB, 1, job.pk)  # one byte of the file for each job
        except OSError:
            yield False
        else:
            job.refresh_from_db()
            yield job.is_open


def process_jobs():
    """One pass over all open jobs; a pass that is busy copying one run does not hold up the next pass."""
    for job in Job.objects.filter(is_open=True):
        try:
            with _lock(job) as free:
                if free:
                    _process(job)
        except ClusterUnavailable as e:
            log.warning("Run %s: %s", job.experiment_id, e)
        except Exception:
            log.exception("Run %s could not be processed", job.experiment_id)
