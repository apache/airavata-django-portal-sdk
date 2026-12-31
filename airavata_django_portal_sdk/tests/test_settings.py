import os

BASEDIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

SECRET_KEY = "abc123"
INSTALLED_APPS = [
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'airavata_django_portal_sdk',
    'airavata_django_portal_sdk.plugin_local_records',
    'airavata_django_portal_sdk.plugin_local_jobsub',
]
GATEWAY_ID = "gateway"
GATEWAY_GROUPS = {'adminsGroupId': 'admins', 'readOnlyAdminsGroupId': 'readers', 'defaultGatewayUsersGroupId': 'users'}
SSH_JOB_SUBMISSION = {'SSH_KEY_PATH': '/dev/null'}
GATEWAY_DATA_STORE_DIR = "/tmp"
GATEWAY_DATA_STORE_RESOURCE_ID = "resourceId"
DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.sqlite3',
        'NAME': os.path.join(BASEDIR, 'db.sqlite3'),
    }
}
