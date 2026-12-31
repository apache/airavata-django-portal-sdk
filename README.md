# Airavata Django Portal SDK

[![Build Status](https://travis-ci.com/apache/airavata-django-portal-sdk.svg?branch=master)](https://travis-ci.com/apache/airavata-django-portal-sdk)

The Airavata Django Portal SDK provides libraries that assist in developing
custom Django app extensions to the
[Airavata Django Portal](https://github.com/apache/airavata-django-portal).

See the documentation at https://airavata-django-portal-sdk.readthedocs.io/ for
more details.

## Getting Started

To integrate the SDK with an Airavata Django Portal custom app, add

```
airavata-django-portal-sdk
```

to the `install_requires` list in your setup.cfg or setup.py file. Then
reinstall the Django app with

```
pip install -e .
```

(see your Airavata Django custom app's README for details)

You can also just install the library with:

```
pip install airavata-django-portal-sdk
```

## Services and plugins

`airavata_django_portal_sdk/services.py` lists what the portal needs from each of its services: `records`, `accounts`,
`groups`, `profiles` and `jobsub`. The portal has an implementation of each, which uses Airavata. `PORTAL_SERVICES` in
its `settings_local.py` replaces any of them. The SDK has two replacements, off by default:

| Plugin | What it does |
|---|---|
| `plugin_local_records` | Projects, runs, applications and files in the portal's own database |
| `plugin_local_jobsub` | Runs jobs on a Slurm cluster over SSH, with the portal's key |

```
PORTAL_PLUGINS = [
    'airavata_django_portal_sdk.plugin_local_records',
    'airavata_django_portal_sdk.plugin_local_jobsub',
]
PORTAL_SERVICES = {
    'records': 'airavata_django_portal_sdk.plugin_local_records.records.Records',
    'jobsub': 'airavata_django_portal_sdk.plugin_local_jobsub.jobs.Jobsub',
}
GATEWAY_DATA_STORE_DIR = '/data/users'  # has a folder for each user; the same as in USER_STORAGES
GATEWAY_DATA_STORE_RESOURCE_ID = 'local'  # also as in USER_STORAGES
SSH_JOB_SUBMISSION = {'SSH_KEY_PATH': '/home/portal/.ssh/id_ed25519'}
GATEWAY_GROUPS = {  # IDs, from the groups service in use
    'adminsGroupId': '...',
    'readOnlyAdminsGroupId': '...',
    'defaultGatewayUsersGroupId': '...',
}
```

Then run `manage.py migrate`. `plugin_local_jobsub` also needs the cluster in the portal user's `known_hosts`, and
`manage.py process_jobs` every minute, run as that user.

- Airavata accepts only users who sign in through Keycloak: its `records`, `groups` and `profiles` need its `accounts`.
- Airavata runs only the jobs of its own records: its `records` and `jobsub` go together.
- `plugin_local_jobsub` works with any other `records` whose files are on the portal's own disk.
- Clusters and group resource profiles are entries in `/djadmin`, in the form of Airavata's objects.
- An output of an application has the name of its file in the job's folder as its value, for example `results/*.gz`.
- The plugins need Python 3.10 or newer.

## Migrations

```
django-admin makemigrations --settings=airavata_django_portal_sdk.tests.test_settings airavata_django_portal_sdk
```

## Developing

### Setting up dev environment

To generate the documentation,
[create a virtual environment](https://docs.python.org/3/tutorial/venv.html) and
then:

```
source venv/bin/activate
pip install --upgrade pip setuptools wheel
pip install -r requirements-dev.txt
```

### Documentation

```
mkdocs serve
```

### Running tests

```
pytest
```

or

```
django-admin test --settings airavata_django_portal_sdk.tests.test_settings
```

or use tox to run the tests in all supported Python environments

```
tox
```

### Running flake8

```
flake8 .
```

### Automatically formatting Python code

```
autopep8 -i -aaa -r .
isort .
```

### Making a new release

1. Update the version in setup.py
2. Tag the repo with the same version, with the format `v${version_number}`. For
   example, if the version number in setup.py is "1.2" then tag the repo with
   "v1.2".

   ```
   VERSION=...
   git tag -m $VERSION $VERSION
   git push --follow-tags
   ```

3. In a clean checkout

   ```
   cd /tmp/
   git clone /path/to/airavata-django-portal-sdk/ -b $VERSION
   cd airavata-django-portal-sdk
   python3 -m venv venv
   source venv/bin/activate
   python3 -m pip install --upgrade build
   python3 -m build
   ```

4. Push to pypi.org. Optionally can push to test.pypi.org. See
   <https://packaging.python.org/tutorials/packaging-projects/> for more info.

   ```
   python3 -m pip install --upgrade twine
   python3 -m twine upload dist/*
   ```
