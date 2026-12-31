"""The portal's replaceable services: what each must provide, and where to get the one in use.

settings.PORTAL_SERVICES names an implementation by its path; the others are the portal's
own, which use Airavata. An implementation reaches the other services with get(), never by
importing them, so each can be replaced alone.

A call has the name, arguments and objects of Airavata's API. The calls of Airavata that are
not listed here are optional: the pages that need them answer "not supported".
"""
from functools import lru_cache

from airavata.api import Airavata
from airavata.service.profile.groupmanager.cpi import GroupManagerService
from airavata.service.profile.iam.admin.services.cpi import IamAdminServices
from airavata.service.profile.user.cpi import UserProfileService
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.utils.module_loading import import_string
from rest_framework.exceptions import APIException


class NotSupported(APIException):
    status_code = 501


class Refused(APIException):
    """A request that cannot be done; the message is for the user."""
    status_code = 400


class Service:
    api = None
    calls = ''

    def __init_subclass__(cls):
        missing = [name for name in cls.calls.split() if not hasattr(cls, name)]
        if missing and Service not in cls.__bases__:
            raise TypeError(f"{cls.__name__} lacks {', '.join(missing)}")

    def __getattr__(self, name):
        if name.startswith('_'):
            raise AttributeError(name)

        def not_supported(*args, **kwargs):
            raise NotSupported(f'This portal does not support {name}')
        return not_supported


class Records(Service):
    """Projects, runs, applications, clusters and files."""
    api = Airavata.Iface
    calls = '''
        getUserProjects getProject createProject updateProject
        getExperiment createExperiment updateExperiment cloneExperiment getExperimentStatus
        getExperimentsInProject searchExperiments getExperimentStatistics
        getJobStatuses getJobDetails recordJob
        registerDataProduct getDataProduct
        getAllAppModules getAccessibleAppModules getApplicationModule
        registerApplicationModule updateApplicationModule deleteApplicationModule
        getAllApplicationInterfaces getApplicationInterface
        registerApplicationInterface updateApplicationInterface deleteApplicationInterface
        getAllApplicationDeployments getAccessibleApplicationDeployments getApplicationDeployment
        getApplicationDeploymentsForAppModuleAndGroupResourceProfile
        registerApplicationDeployment updateApplicationDeployment deleteApplicationDeployment
        getAvailableAppInterfaceComputeResources getComputeResource getAllComputeResourceNames
        getAllStorageResourceNames getGroupResourceList getGroupResourceProfile getAllCredentialSummaries
        getGatewayGroups userHasAccess getAllAccessibleUsers getAllDirectlyAccessibleUsers
        getAllAccessibleGroups getAllDirectlyAccessibleGroups getAllNotifications
    '''
    # recordJob(experimentId, state, jobId=None, error='', outputs=None) is not Airavata's. Jobsub reports with it:
    # state is a name of ExperimentState, error is for the user, outputs is {output name: [paths of its files]}


class Accounts(Service):
    """Accounts and their passwords. The portal calls this for itself, not for a user.

    Only Airavata's implementation gets a Keycloak token for that; others get an empty one.
    """
    api = IamAdminServices.Iface
    calls = '''
        isUsernameAvailable registerUser isUserExist isUserEnabled enableUser deleteUser
        getUser getUsers resetUserPassword
    '''


class Groups(Service):
    """Groups of users."""
    api = GroupManagerService.Iface
    calls = '''
        getGroups getGroup getAllGroupsUserBelongs hasAdminAccess createGroup updateGroup deleteGroup
        addUsersToGroup removeUsersFromGroup addGroupAdmins removeGroupAdmins
    '''


class Profiles(Service):
    """What users tell about themselves."""
    api = UserProfileService.Iface
    calls = 'doesUserExist initializeUserProfile getUserProfileById getAllUserProfilesInGateway updateUserProfile'


class Jobsub(Service):
    """Runs the job of an experiment, which it reads from Records.

    Its calls: launch and cancel(authzToken, airavataExperimentId, gatewayId).
    """
    calls = 'launch cancel'


@lru_cache(maxsize=None)
def get(name):
    """The implementation in use, built when it is first needed."""
    unknown = set(settings.PORTAL_SERVICES) - set(settings.DEFAULT_PORTAL_SERVICES)
    if unknown:
        raise ImproperlyConfigured(f"PORTAL_SERVICES: unknown service {', '.join(unknown)}")
    return import_string({**settings.DEFAULT_PORTAL_SERVICES, **settings.PORTAL_SERVICES}[name])()
