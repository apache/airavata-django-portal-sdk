"""Projects, runs, applications, clusters and files in the portal's own database.

Nothing is shared: users reach only their own projects, runs and files. Members of the
group settings.GATEWAY_GROUPS['adminsGroupId'] maintain the applications.
"""
import mimetypes
import os
import re
import time
import uuid
from urllib.parse import quote

from airavata.api.error.ttypes import AuthorizationException
from airavata.model.appcatalog.gatewaygroups.ttypes import GatewayGroups
from airavata.model.application.io.ttypes import DataType
from airavata.model.commons.ttypes import ErrorModel
from airavata.model.data.replica.ttypes import (
    DataProductModel,
    DataProductType,
    DataReplicaLocationModel,
    ReplicaLocationCategory,
    ReplicaPersistentType
)
from airavata.model.experiment.ttypes import (
    ExperimentModel,
    ExperimentSearchFields,
    ExperimentStatistics,
    ExperimentSummaryModel
)
from airavata.model.group.ttypes import ResourcePermissionType
from airavata.model.job.ttypes import JobModel
from airavata.model.status.ttypes import (
    ExperimentState,
    ExperimentStatus,
    JobState,
    JobStatus
)
from airavata.model.workspace.ttypes import Project as ProjectModel
from django.conf import settings
from django.db import transaction

from airavata_django_portal_sdk import services
from airavata_django_portal_sdk.models import UserFiles

from . import entries
from .convert import from_json, to_json
from .models import Entry, Project, Run

Kind = Entry.Kind

JOB_STATES = {'LAUNCHED': JobState.QUEUED, 'EXECUTING': JobState.ACTIVE, 'CANCELING': JobState.ACTIVE,
              'COMPLETED': JobState.COMPLETE, 'CANCELED': JobState.CANCELED, 'FAILED': JobState.FAILED}
SEARCHES = {
    ExperimentSearchFields.EXPERIMENT_NAME: 'name__icontains',
    ExperimentSearchFields.EXPERIMENT_DESC: 'description__icontains',
    ExperimentSearchFields.APPLICATION_ID: 'application',
    ExperimentSearchFields.PROJECT_ID: 'project_id',
    ExperimentSearchFields.USER_NAME: 'owner',
    ExperimentSearchFields.JOB_ID: 'job_id',
    ExperimentSearchFields.STATUS: 'state',
    ExperimentSearchFields.FROM_DATE: 'creation_time__gte',
    ExperimentSearchFields.TO_DATE: 'creation_time__lte',
}


def _now():
    return int(time.time() * 1000)


def _new_id(name):
    return '{}_{}'.format(re.sub(r'[^A-Za-z0-9-]+', '_', name or '').strip('_-')[:100] or 'id', uuid.uuid4())


def _user(token):
    username = token.claimsMap.get('userName')
    if not username:
        raise AuthorizationException('Not signed in')
    return username


def _internal_id(token):
    return '{}@{}'.format(_user(token), settings.GATEWAY_ID)


def _in_group(token, *names):
    groups = services.get('groups').getAllGroupsUserBelongs(token, _internal_id(token))
    return bool({group.id for group in groups} & {settings.GATEWAY_GROUPS[name] for name in names})


def _require(allowed):
    if not allowed:
        raise AuthorizationException('You are not allowed to do this')


def _page(rows, limit, offset):
    return rows[offset:offset + limit] if limit > 0 else rows[offset:]


# --- Runs ---

def _write(run, experiment):
    """Store what the user may choose."""
    owned = Project.objects.filter(owner=run.owner, project_id=experiment.projectId)
    if not owned.exists():
        raise services.Refused('This project does not exist')
    choice = experiment.userConfigurationData
    home = os.path.realpath(os.path.join(settings.GATEWAY_DATA_STORE_DIR, run.owner))
    if choice.experimentDataDir and not os.path.realpath(
            os.path.join(home, choice.experimentDataDir)).startswith(home + os.sep):
        raise services.Refused('The folder of the run is not among your files')
    experiment.experimentStatus = experiment.errors = experiment.processes = None
    experiment.experimentOutputs = entries.get(Kind.INTERFACE, experiment.executionId).applicationOutputs
    run.project_id, run.name, run.description = experiment.projectId, experiment.experimentName, experiment.description
    run.application = experiment.executionId
    run.cluster = choice.computationalResourceScheduling.resourceHostId or ''
    run.data = to_json(experiment)
    run.save()


def _read(run):
    experiment = from_json(ExperimentModel, run.data)
    experiment.experimentId, experiment.userName = run.experiment_id, run.owner
    experiment.gatewayId, experiment.creationTime = settings.GATEWAY_ID, run.creation_time
    experiment.projectId, experiment.executionId = run.project_id, run.application
    experiment.experimentName, experiment.description = run.name, run.description
    experiment.experimentType = experiment.experimentType or 0
    experiment.experimentStatus = [ExperimentStatus(
        state=ExperimentState._NAMES_TO_VALUES[run.state], timeOfStateChange=run.state_time)]
    experiment.errors = [ErrorModel(errorId='job', creationTime=run.state_time, userFriendlyMessage=run.error,
                                    actualErrorMessage=run.error, rootCauseErrorIdList=[])] if run.error else []
    return experiment


def _summary(run):
    return ExperimentSummaryModel(
        experimentId=run.experiment_id, projectId=run.project_id, gatewayId=settings.GATEWAY_ID,
        creationTime=run.creation_time, userName=run.owner, name=run.name, description=run.description,
        executionId=run.application, resourceHostId=run.cluster, experimentStatus=run.state,
        statusUpdateTime=run.state_time)


def _job_status(run):
    return JobStatus(jobState=JOB_STATES.get(run.state, JobState.UNKNOWN), reason=run.error,
                     timeOfStateChange=run.state_time)


def _file_uri(username, path):
    """The address of a file, new or as the portal's storage already knows it."""
    known = {'username': username, 'file_path': path, 'file_resource_id': settings.GATEWAY_DATA_STORE_RESOURCE_ID}
    # Compare here: the database may take A.txt for a.txt
    return (next((file for file in UserFiles.objects.filter(**known) if file.file_path == path), None)
            or UserFiles.objects.create(file_dpu='airavata-dp://{}'.format(uuid.uuid4()), **known)).file_dpu


class Records(services.Records):

    # Projects

    def _projects(self, token):
        return Project.objects.filter(owner=_user(token))

    def _project(self, row):
        return ProjectModel(
            projectID=row.project_id, owner=row.owner, gatewayId=settings.GATEWAY_ID, name=row.name,
            description=row.description, sharedUsers=[], sharedGroups=[], creationTime=row.creation_time)

    def getUserProjects(self, authzToken, gatewayId, userName, limit, offset):
        rows = self._projects(authzToken)
        if not rows.exists():  # as Airavata gives each new user
            Project.objects.get_or_create(
                project_id='Default_Project_' + _user(authzToken), owner=_user(authzToken),
                defaults={'name': 'Default Project', 'creation_time': _now()})
        return [self._project(row) for row in _page(rows.order_by('-creation_time'), limit, offset)]

    def getProject(self, authzToken, projectId):
        return self._project(self._projects(authzToken).get(project_id=projectId))

    def createProject(self, authzToken, gatewayId, project):
        return Project.objects.create(
            project_id=_new_id(project.name), owner=_user(authzToken), name=project.name,
            description=project.description, creation_time=_now()).project_id

    def updateProject(self, authzToken, projectId, updatedProject):
        row = self._projects(authzToken).get(project_id=projectId)
        row.name, row.description = updatedProject.name, updatedProject.description
        row.save()

    # Runs

    def _runs(self, token):
        return Run.objects.filter(owner=_user(token))

    def getExperiment(self, authzToken, airavataExperimentId):
        return _read(self._runs(authzToken).get(experiment_id=airavataExperimentId))

    def createExperiment(self, authzToken, gatewayId, experiment):
        now = _now()
        run = Run(experiment_id=_new_id(experiment.experimentName), owner=_user(authzToken),
                  creation_time=now, state_time=now)
        _write(run, experiment)
        return run.experiment_id

    def updateExperiment(self, authzToken, airavataExperimentId, experiment):
        with transaction.atomic():
            run = self._runs(authzToken).select_for_update().get(experiment_id=airavataExperimentId)
            if run.state != 'CREATED':
                raise services.Refused('This run is already launched')
            # Of two launches at once, the later one may still name an upload that the other has moved
            for item in experiment.experimentInputs or []:
                if item.type in (DataType.URI, DataType.URI_COLLECTION):
                    for uri in filter(None, (item.value or '').split(',')):
                        if not os.path.isfile(self._path(authzToken, uri)):
                            raise services.Refused('The file of input "{}" does not exist'.format(item.name))
            _write(run, experiment)

    def cloneExperiment(self, authzToken, existingExperimentID, newExperimentName, newExperimentProjectId):
        experiment = self.getExperiment(authzToken, existingExperimentID)
        experiment.experimentName = newExperimentName
        experiment.projectId = newExperimentProjectId or experiment.projectId
        return self.createExperiment(authzToken, settings.GATEWAY_ID, experiment)

    def getExperimentStatus(self, authzToken, airavataExperimentId):
        return self.getExperiment(authzToken, airavataExperimentId).experimentStatus[0]

    def getJobStatuses(self, authzToken, airavataExperimentId):
        run = self._runs(authzToken).get(experiment_id=airavataExperimentId)
        return {run.job_id: _job_status(run)} if run.job_id else {}

    def getJobDetails(self, authzToken, airavataExperimentId):
        run = self._runs(authzToken).get(experiment_id=airavataExperimentId)
        return [JobModel(jobId=run.job_id, taskId='', processId='', jobDescription='', jobName=run.name,
                         creationTime=run.state_time, jobStatuses=[_job_status(run)])] if run.job_id else []

    @transaction.atomic
    def recordJob(self, experimentId, state, jobId=None, error='', outputs=None):
        run = Run.objects.select_for_update().get(experiment_id=experimentId)
        if run.state != state:
            run.state, run.state_time = state, _now()
        run.error = error
        if jobId is not None:
            run.job_id = jobId
        for output in run.data.get('experimentOutputs', []):
            paths = (outputs or {}).get(output['name'])
            if paths:
                output['value'] = ','.join(_file_uri(run.owner, path) for path in paths)
        run.save()

    def getExperimentsInProject(self, authzToken, projectId, limit, offset):
        rows = self._runs(authzToken).filter(project_id=projectId).order_by('-creation_time')
        return [_read(run) for run in _page(rows, limit, offset)]

    def searchExperiments(self, authzToken, gatewayId, userName, filters, limit, offset):
        chosen = {SEARCHES[field]: value for field, value in (filters or {}).items() if value != 'ALL'}
        try:
            rows = self._runs(authzToken).filter(**chosen).order_by('-creation_time')
        except ValueError:
            raise services.Refused('A date of the search is not a number')
        return [_summary(run) for run in _page(rows, limit, offset)]

    def getExperimentStatistics(self, authzToken, gatewayId, fromTime, toTime, userName, applicationName,
                                resourceHostName, limit, offset):
        _require(_in_group(authzToken, 'adminsGroupId', 'readOnlyAdminsGroupId'))
        # The page sends IDs for the application and the cluster
        chosen = {'owner': userName, 'application': applicationName, 'cluster': resourceHostName}
        rows = Run.objects.filter(creation_time__range=(fromTime, toTime),
                                  **{k: v for k, v in chosen.items() if v}).order_by('-creation_time')
        result = ExperimentStatistics()
        for kind, states in {
                'all': None, 'completed': ['COMPLETED'], 'cancelled': ['CANCELING', 'CANCELED'], 'failed': ['FAILED'],
                'created': ['CREATED'], 'running': ['VALIDATED', 'LAUNCHED', 'EXECUTING']}.items():
            some = rows.filter(state__in=states) if states else rows
            setattr(result, kind + 'ExperimentCount', some.count())
            setattr(result, kind + 'Experiments', [_summary(run) for run in _page(some, limit, offset)])
        return result

    # Files. The portal's storage keeps the address, owner and path of each in UserFiles

    def _path(self, token, uri):
        file = UserFiles.objects.filter(username=_user(token), file_dpu=uri).first()
        if file:
            return file.file_path
        # The storage forgets a file that the user deletes; the runs that name it stay readable
        if self._runs(token).filter(data__icontains=uri).exists():
            return os.path.join(settings.GATEWAY_DATA_STORE_DIR, _user(token), 'deleted file')
        raise UserFiles.DoesNotExist('This file does not exist')

    def registerDataProduct(self, authzToken, dataProductModel):
        return 'airavata-dp://{}'.format(uuid.uuid4())

    def getDataProduct(self, authzToken, dataProductUri):
        path = self._path(authzToken, dataProductUri)
        name = os.path.basename(path)
        info = os.stat(path) if os.path.exists(path) else None
        mime_type = mimetypes.guess_type(name)[0]
        return DataProductModel(
            productUri=dataProductUri, gatewayId=settings.GATEWAY_ID, ownerName=_user(authzToken), productName=name,
            dataProductType=DataProductType.FILE, productSize=info.st_size if info else 0,
            creationTime=int(info.st_ctime * 1000) if info else 0,
            lastModifiedTime=int(info.st_mtime * 1000) if info else 0,
            productMetadata={'mime-type': mime_type} if mime_type else {},
            replicaLocations=[DataReplicaLocationModel(
                storageResourceId=settings.GATEWAY_DATA_STORE_RESOURCE_ID, replicaName=name, filePath=quote(path),
                replicaLocationCategory=ReplicaLocationCategory.GATEWAY_DATA_STORE,
                replicaPersistentType=ReplicaPersistentType.TRANSIENT)])

    # Applications

    def _every(self, token, kind):
        _user(token)
        return entries.every(kind)

    def _get(self, token, kind, entry_id):
        _user(token)
        return entries.get(kind, entry_id)

    def _save(self, token, kind, entry_id, value):
        _require(_in_group(token, 'adminsGroupId'))
        return entries.save(kind, entry_id, value)

    def _delete(self, token, kind, entry_id):
        _require(_in_group(token, 'adminsGroupId'))
        return bool(Entry.objects.filter(kind=kind, entry_id=entry_id).delete()[0])

    def getAllAppModules(self, authzToken, gatewayId):
        return sorted(self._every(authzToken, Kind.MODULE), key=lambda m: m.appModuleName)

    getAccessibleAppModules = getAllAppModules

    def getApplicationModule(self, authzToken, appModuleId):
        return self._get(authzToken, Kind.MODULE, appModuleId)

    def registerApplicationModule(self, authzToken, gatewayId, applicationModule):
        return self._save(authzToken, Kind.MODULE, _new_id(applicationModule.appModuleName), applicationModule)

    def updateApplicationModule(self, authzToken, appModuleId, applicationModule):
        return bool(self._save(authzToken, Kind.MODULE, appModuleId, applicationModule))

    def deleteApplicationModule(self, authzToken, appModuleId):
        return self._delete(authzToken, Kind.MODULE, appModuleId)

    def getAllApplicationInterfaces(self, authzToken, gatewayId):
        return sorted(self._every(authzToken, Kind.INTERFACE), key=lambda i: i.applicationName)

    def getApplicationInterface(self, authzToken, appInterfaceId):
        return self._get(authzToken, Kind.INTERFACE, appInterfaceId)

    def registerApplicationInterface(self, authzToken, gatewayId, applicationInterface):
        return self._save(authzToken, Kind.INTERFACE, _new_id(applicationInterface.applicationName),
                          applicationInterface)

    def updateApplicationInterface(self, authzToken, appInterfaceId, applicationInterface):
        return bool(self._save(authzToken, Kind.INTERFACE, appInterfaceId, applicationInterface))

    def deleteApplicationInterface(self, authzToken, appInterfaceId):
        return self._delete(authzToken, Kind.INTERFACE, appInterfaceId)

    def getAllApplicationDeployments(self, authzToken, gatewayId):
        return self._every(authzToken, Kind.DEPLOYMENT)

    def getAccessibleApplicationDeployments(self, authzToken, gatewayId, permissionType):
        return self._every(authzToken, Kind.DEPLOYMENT)

    def getApplicationDeploymentsForAppModuleAndGroupResourceProfile(self, authzToken, appModuleId,
                                                                     groupResourceProfileId):
        profile = self.getGroupResourceProfile(authzToken, groupResourceProfileId)
        clusters = {preference.computeResourceId for preference in profile.computePreferences}
        return [d for d in entries.every(Kind.DEPLOYMENT)
                if d.appModuleId == appModuleId and d.computeHostId in clusters]

    def getApplicationDeployment(self, authzToken, appDeploymentId):
        return self._get(authzToken, Kind.DEPLOYMENT, appDeploymentId)

    def registerApplicationDeployment(self, authzToken, gatewayId, applicationDeployment):
        return self._save(authzToken, Kind.DEPLOYMENT, _new_id(applicationDeployment.appModuleId),
                          applicationDeployment)

    def updateApplicationDeployment(self, authzToken, appDeploymentId, applicationDeployment):
        return bool(self._save(authzToken, Kind.DEPLOYMENT, appDeploymentId, applicationDeployment))

    def deleteApplicationDeployment(self, authzToken, appDeploymentId):
        return self._delete(authzToken, Kind.DEPLOYMENT, appDeploymentId)

    # Clusters

    def getAvailableAppInterfaceComputeResources(self, authzToken, appInterfaceId):
        modules = self.getApplicationInterface(authzToken, appInterfaceId).applicationModules
        used = {d.computeHostId for d in entries.every(Kind.DEPLOYMENT) if d.appModuleId in modules}
        return {i: name for i, name in self.getAllComputeResourceNames(authzToken).items() if i in used}

    def getComputeResource(self, authzToken, computeResourceId):
        return self._get(authzToken, Kind.CLUSTER, computeResourceId)

    def getAllComputeResourceNames(self, authzToken):
        return {c.computeResourceId: c.hostName for c in self._every(authzToken, Kind.CLUSTER)}

    def getAllStorageResourceNames(self, authzToken):
        return {}

    def getGroupResourceList(self, authzToken, gatewayId):
        return self._every(authzToken, Kind.PROFILE)

    def getGroupResourceProfile(self, authzToken, groupResourceProfileId):
        return self._get(authzToken, Kind.PROFILE, groupResourceProfileId)

    def getAllCredentialSummaries(self, authzToken, type):
        return []

    # Access

    def getGatewayGroups(self, authzToken):
        return GatewayGroups(gatewayId=settings.GATEWAY_ID, **settings.GATEWAY_GROUPS)

    def userHasAccess(self, authzToken, resourceId, permissionType):
        if (self._runs(authzToken).filter(experiment_id=resourceId).exists()
                or self._projects(authzToken).filter(project_id=resourceId).exists()):
            return True
        return Entry.objects.filter(entry_id=resourceId).exists() and (
            permissionType == ResourcePermissionType.READ or _in_group(authzToken, 'adminsGroupId'))

    def getAllAccessibleUsers(self, authzToken, resourceId, permissionType):
        _require(self.userHasAccess(authzToken, resourceId, permissionType))
        return [_internal_id(authzToken)]

    getAllDirectlyAccessibleUsers = getAllAccessibleUsers

    def getAllAccessibleGroups(self, authzToken, resourceId, permissionType):
        _require(self.userHasAccess(authzToken, resourceId, permissionType))
        return []

    getAllDirectlyAccessibleGroups = getAllAccessibleGroups

    def getAllNotifications(self, authzToken, gatewayId):
        return []
