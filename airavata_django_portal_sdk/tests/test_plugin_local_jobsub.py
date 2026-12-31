import os
import subprocess
import tempfile
from types import SimpleNamespace
from unittest import mock

from airavata.model.appcatalog.appdeployment.ttypes import (
    ApplicationDeploymentDescription,
    CommandObject,
    SetEnvPaths
)
from airavata.model.appcatalog.appinterface.ttypes import (
    ApplicationInterfaceDescription
)
from airavata.model.appcatalog.computeresource.ttypes import (
    BatchQueue,
    ComputeResourceDescription
)
from airavata.model.appcatalog.groupresourceprofile.ttypes import (
    GroupComputeResourcePreference,
    GroupResourceProfile
)
from airavata.model.application.io.ttypes import (
    DataType,
    InputDataObjectType,
    OutputDataObjectType
)
from airavata.model.data.replica.ttypes import (
    DataProductModel,
    DataReplicaLocationModel
)
from airavata.model.experiment.ttypes import (
    ExperimentModel,
    UserConfigurationDataModel
)
from airavata.model.scheduling.ttypes import (
    ComputationalResourceSchedulingModel
)
from airavata.model.security.ttypes import AuthzToken
from airavata.model.status.ttypes import ExperimentState, ExperimentStatus
from django.test import TestCase, override_settings

from airavata_django_portal_sdk import services
from airavata_django_portal_sdk.plugin_local_jobsub import jobs
from airavata_django_portal_sdk.plugin_local_jobsub.models import Job


class FakeCluster:
    """Answers like Slurm; a test sets what goes wrong."""

    def __init__(self):
        self.state, self.sbatch, self.submitted = None, (0, 'Submitted batch job 7', ''), 0
        self.files = '0 results/a.gz\0' '0 results/a;b.gz\0' '0 a\n0 /etc/x\0' '0 b/../../x\0' '1 stdout.txt\0' '2 stderr.txt\0'
        self.copy, self.cancelled = mock.Mock(), []

    def find(self, job):
        return ['7', self.state, '0:0'] if self.state else None

    def run(self, command):
        code, out, err = 0, self.files, ''
        if command.startswith('sbatch'):
            self.submitted += 1
            code, out, err = self.sbatch
        elif command.startswith('scancel'):
            self.cancelled.append(command)
        return SimpleNamespace(returncode=code, stdout=out, stderr=err)


class FakeRecords:
    """A records service with one run; any implementation of the interface would do."""

    def __init__(self, folder):
        self.state, self.error, self.outputs, self.file = 'CREATED', '', None, os.path.join(folder, 'my data.bw')
        with open(self.file, 'w') as f:
            f.write('data')
        self.experiment = ExperimentModel(
            experimentId='run_1', userName='alice1', executionId='app', experimentInputs=[
                InputDataObjectType(name='prefix', value='x; id', applicationArgument='--overwrite', inputOrder=0),
                InputDataObjectType(name='plus', value='dp1', type=DataType.STRING)],
            userConfigurationData=UserConfigurationDataModel(
                experimentDataDir=os.path.join(folder, 'run_1'), groupResourceProfileId='profile',
                computationalResourceScheduling=ComputationalResourceSchedulingModel(
                    resourceHostId='cluster', queueName='shared', nodeCount=1, wallTimeLimit=30)))

    def getExperiment(self, token, experiment_id):
        self.experiment.experimentStatus = [ExperimentStatus(state=ExperimentState._NAMES_TO_VALUES[self.state])]
        return self.experiment

    def getApplicationInterface(self, token, interface_id):
        inputs = (('minus', DataType.URI, '--minus', False), ('plus', DataType.URI, '', True),
                  ('prefix', DataType.STRING, '', True))
        outputs = [OutputDataObjectType(name='peaks', type=DataType.URI, value='results/*.gz', isRequired=True),
                   OutputDataObjectType(name='log', type=DataType.STDOUT)]
        return ApplicationInterfaceDescription(applicationOutputs=outputs, applicationModules=['module'], applicationInputs=[
            InputDataObjectType(name=name, type=type, applicationArgument=argument, isRequired=required,
                                inputOrder=order, requiredToAddedToCommandLine=True)
            for order, (name, type, argument, required) in enumerate(inputs)])

    def getApplicationDeploymentsForAppModuleAndGroupResourceProfile(self, token, module_id, profile_id):
        return [ApplicationDeploymentDescription(
            computeHostId='cluster', executablePath='/opt/app.sh', moduleLoadCmds=[
                CommandObject('module load app', 0), CommandObject('#SBATCH --gpus=1', 1)],
            libPrependPaths=[SetEnvPaths('LIBS', '/opt/lib')], libAppendPaths=[SetEnvPaths('LIBS', '/usr/x')],
            postJobCommands=[CommandObject('rm big.tmp')])]

    def getGroupResourceProfile(self, token, profile_id):
        return GroupResourceProfile(computePreferences=[GroupComputeResourcePreference(
            computeResourceId='cluster', loginUserName='portal', scratchLocation='/scratch',
            allocationProjectNumber='abc123')])

    def getComputeResource(self, token, resource_id):
        return ComputeResourceDescription(hostName='cluster.example.org', batchQueues=[
            BatchQueue(queueName='shared', maxRunTime=60, maxNodes=1)])

    def getDataProduct(self, token, uri):
        path = 'file://portal.example.org:' + self.file.replace(' ', '%20')
        return DataProductModel(replicaLocations=[DataReplicaLocationModel(filePath=path)])

    def recordJob(self, experiment_id, state, job_id=None, error='', outputs=None):
        self.state, self.error, self.outputs = state, error, outputs


class JobTests(TestCase):

    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(override_settings(GATEWAY_DATA_STORE_DIR=folder))
        self.records, self.cluster, self.service = FakeRecords(folder), FakeCluster(), jobs.Jobsub()
        self.enterContext(mock.patch.object(services, 'get', lambda name: self.records))
        self.enterContext(mock.patch.object(jobs, 'Cluster', lambda target: self.cluster))
        self.alice = AuthzToken(accessToken='', claimsMap={'userName': 'alice1'})

    def launch(self):
        self.service.launch(self.alice, 'run_1', 'gw')

    def after_pass(self):
        jobs.process_jobs()
        return self.records.state, Job.objects.get().is_open

    def test_launch_writes_the_job(self):
        self.launch()
        job = Job.objects.get()
        self.assertEqual((self.records.state, job.target, job.remote_folder, job.files), (
            'VALIDATED', 'portal@cluster.example.org', '/scratch/alice1/run_1', [self.records.file]))
        options, commands = job.script.split('\n\n', 1)
        self.assertIn('#SBATCH --partition=shared\n#SBATCH --account=abc123\n#SBATCH --nodes=1\n#SBATCH --time=30\n'
                      '#SBATCH --gpus=1\n', options)
        self.assertNotIn('module load', options)
        self.assertIn('module load app\n', commands)
        paths = [line for line in commands.split('\n') if line.startswith('export')]
        shown = subprocess.run(['bash', '-c', '\n'.join(paths + ['echo $LIBS'])], capture_output=True, text=True)
        self.assertEqual(shown.stdout, '/opt/lib:/usr/x\n')
        # No option for the empty input; order, type and options are the application's, not the user's
        self.assertIn("\n/opt/app.sh 'my data.bw' 'x;' id\ncode=$?\necho $code > /scratch/alice1/run_1/.started/code\nrm big.tmp\nexit $code\n", commands)

    def test_refused_launches(self):
        self.launch()
        for state in ('VALIDATED', 'CREATED'):  # the second: two launches at the same moment
            self.records.state = state
            with self.assertRaises(services.Refused):
                self.launch()
        Job.objects.all().delete()
        with self.assertRaises(services.Refused):
            self.service.launch(AuthzToken(accessToken='', claimsMap={'userName': 'mallory'}), 'run_1', 'gw')
        for name in ('--overwrite', 'submit.sh'):
            os.rename(self.records.file, os.path.join(os.path.dirname(self.records.file), name))
            self.records.file = os.path.join(os.path.dirname(self.records.file), name)
            with self.assertRaises(services.Refused):
                self.launch()
        os.rename(self.records.file, os.path.join(os.path.dirname(self.records.file), 'data.bw'))
        self.records.file = os.path.join(os.path.dirname(self.records.file), 'data.bw')
        choice = self.records.experiment.userConfigurationData.computationalResourceScheduling
        for field, value in (('wallTimeLimit', 61), ('nodeCount', 2), ('queueName', 'other')):
            with self.subTest(field), mock.patch.object(choice, field, value), self.assertRaises(services.Refused):
                self.launch()
        self.records.experiment.experimentInputs = []
        with self.assertRaises(services.Refused):
            self.launch()
        self.assertFalse(Job.objects.exists())

    def test_run_completes(self):
        self.launch()
        self.assertEqual(self.after_pass(), ('LAUNCHED', True))
        self.cluster.state = 'RUNNING'
        self.assertEqual(self.after_pass(), ('EXECUTING', True))
        self.cluster.state = 'COMPLETED'
        self.assertEqual(self.after_pass(), ('COMPLETED', False))
        self.assertEqual(self.cluster.submitted, 1)
        folder = Job.objects.get().folder
        self.assertEqual(self.records.outputs, {
            'peaks': [folder + '/results/a.gz'], 'log': [folder + '/stdout.txt']})
        self.cluster.copy.assert_any_call(
            ['portal@cluster.example.org:/scratch/alice1/run_1/results/a.gz'], folder + '/results')

    def test_input_deleted_before_the_job_is_sent(self):
        self.launch()
        os.remove(self.records.file)
        self.assertEqual(self.after_pass(), ('FAILED', False))
        self.assertIn('my data.bw', self.records.error)
        self.assertEqual(self.cluster.submitted, 0)

    def test_lost_answer_does_not_submit_twice(self):
        self.launch()
        self.cluster.sbatch = (0, '', '')
        self.assertEqual(self.after_pass(), ('VALIDATED', True))
        self.cluster.state = 'PENDING'
        self.after_pass()
        self.assertEqual((self.cluster.submitted, Job.objects.get().job_id), (1, '7'))

    def test_retry_leaves_the_files_of_a_possible_job_alone(self):
        self.launch()
        self.cluster.sbatch = (0, '', '')
        self.after_pass()
        copies = self.cluster.copy.call_count
        os.remove(self.records.file)
        self.assertEqual(self.after_pass(), ('VALIDATED', True))
        self.assertEqual((self.cluster.submitted, self.cluster.copy.call_count), (2, copies))

    def test_refused_job_fails_and_busy_cluster_waits(self):
        self.launch()
        for message in ('Unable to contact slurm controller', 'Zero Bytes were transmitted or received', 'QOSMaxSubmitJobPerUserLimit', 'AssocGrpSubmitJobsLimit'):
            self.cluster.sbatch = (1, '', message)
            self.assertEqual(self.after_pass(), ('VALIDATED', True))
        self.cluster.sbatch = (1, '', 'Invalid account')
        self.assertEqual(self.after_pass(), ('FAILED', False))
        self.assertIn('Invalid account', self.records.error)

    def test_failed_copy_is_retried(self):
        self.launch()
        self.after_pass()
        self.cluster.state, self.cluster.copy.side_effect = 'COMPLETED', jobs.ClusterUnavailable
        self.assertEqual(self.after_pass(), ('EXECUTING', True))
        self.assertIn('could not be copied', self.records.error)
        self.cluster.copy.side_effect = None
        self.assertEqual(self.after_pass(), ('COMPLETED', False))

    def test_job_without_a_required_output_fails(self):
        self.launch()
        self.after_pass()
        self.cluster.state, self.cluster.files = 'COMPLETED', '1 stdout.txt\0'
        self.assertEqual(self.after_pass(), ('FAILED', False))
        self.assertIn('peaks', self.records.error)

    def test_cancel(self):
        self.launch()
        self.after_pass()
        self.service.cancel(self.alice, 'run_1', 'gw')
        self.cluster.state = 'RUNNING'
        self.assertEqual(self.after_pass(), ('CANCELING', True))
        self.cluster.state = 'CANCELLED by 1'
        self.assertEqual(self.after_pass(), ('CANCELED', False))
        self.service.cancel(self.alice, 'run_1', 'gw')
        self.assertEqual(self.records.state, 'CANCELED')

    def test_cancel_closes_a_run_without_results(self):
        self.launch()
        self.after_pass()
        self.cluster.state, self.cluster.copy.side_effect = 'COMPLETED', jobs.ClusterUnavailable
        self.after_pass()
        self.service.cancel(self.alice, 'run_1', 'gw')
        self.assertEqual(self.after_pass(), ('CANCELED', False))

    def test_job_that_slurm_no_longer_lists(self):
        self.launch()
        self.after_pass()
        self.assertEqual(self.after_pass(), ('LAUNCHED', True))
        self.assertIn('does not list', self.records.error)
        self.service.cancel(self.alice, 'run_1', 'gw')
        self.assertEqual(self.after_pass(), ('CANCELED', False))

    def test_cancel_after_a_lost_answer_stops_the_job(self):
        self.launch()
        self.cluster.sbatch = (0, '', '')
        self.after_pass()
        self.service.cancel(self.alice, 'run_1', 'gw')
        self.assertEqual(self.after_pass(), ('CANCELED', False))
        self.assertEqual(self.cluster.cancelled, ['scancel --name=run_1'])
