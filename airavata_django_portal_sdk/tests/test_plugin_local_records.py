import os
import tempfile
from unittest import mock

from airavata.api.error.ttypes import AuthorizationException
from airavata.model.appcatalog.appdeployment.ttypes import ApplicationModule
from airavata.model.application.io.ttypes import DataType, InputDataObjectType
from airavata.model.experiment.ttypes import (
    ExperimentModel,
    ExperimentSearchFields,
    UserConfigurationDataModel
)
from airavata.model.group.ttypes import GroupModel
from airavata.model.scheduling.ttypes import (
    ComputationalResourceSchedulingModel
)
from airavata.model.security.ttypes import AuthzToken
from airavata.model.status.ttypes import ExperimentState, JobState
from airavata.model.workspace.ttypes import Project
from django.core.exceptions import ObjectDoesNotExist
from django.test import SimpleTestCase, TestCase, override_settings

from airavata_django_portal_sdk import services
from airavata_django_portal_sdk.models import UserFiles
from airavata_django_portal_sdk.plugin_local_records.convert import (
    from_json,
    to_json
)
from airavata_django_portal_sdk.plugin_local_records.models import Entry, Run
from airavata_django_portal_sdk.plugin_local_records.records import Records


def token(username):
    return AuthzToken(accessToken='', claimsMap={'userName': username})


class ConvertTests(SimpleTestCase):

    def test_there_and_back(self):
        experiment = ExperimentModel(
            experimentName='a', emailAddresses=['a@example.org'],
            experimentInputs=[InputDataObjectType(name='plus', type=DataType.URI, value='1')])
        copy = from_json(ExperimentModel, to_json(experiment))
        self.assertEqual((copy.experimentInputs[0].type, copy.experimentInputs[0].value), (DataType.URI, '1'))
        self.assertEqual((copy.experimentName, copy.emailAddresses), ('a', ['a@example.org']))
        self.assertIs(copy.experimentInputs[0].isRequired, False)


class RecordsTests(TestCase):

    def setUp(self):
        self.folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(override_settings(GATEWAY_DATA_STORE_DIR=self.folder))
        self.groups = mock.Mock()
        self.enterContext(mock.patch.object(services, 'get', lambda name: self.groups))
        self.api, self.alice, self.mallory = Records(), token('alice1'), token('mallory')
        Entry.objects.create(entry_id='app', kind='interface', data={
            'applicationName': 'App', 'applicationOutputs': [{'name': 'peaks', 'type': DataType.URI_COLLECTION}]})
        self.project = self.api.createProject(self.alice, '', Project(name='P'))

    def experiment(self, **fields):
        return ExperimentModel(**{
            'experimentName': 'run', 'projectId': self.project, 'executionId': 'app',
            'userConfigurationData': UserConfigurationDataModel(
                computationalResourceScheduling=ComputationalResourceSchedulingModel(resourceHostId='cluster')),
            **fields})

    def test_only_administrators_change_applications(self):
        self.groups.getAllGroupsUserBelongs.return_value = [GroupModel(id='other', name='Admin Users')]
        module = ApplicationModule(appModuleName='App')
        with self.assertRaises(AuthorizationException):
            self.api.registerApplicationModule(self.alice, '', module)
        self.groups.getAllGroupsUserBelongs.return_value = [GroupModel(id='admins', name='Whatever')]
        self.assertTrue(self.api.registerApplicationModule(self.alice, '', module))

    def test_each_user_sees_only_their_own(self):
        run = self.api.createExperiment(self.alice, '', self.experiment())
        for call, item in ((self.api.getProject, self.project), (self.api.getExperiment, run)):
            self.assertTrue(call(self.alice, item))
            with self.assertRaises(ObjectDoesNotExist):
                call(self.mallory, item)
            with self.assertRaises(AuthorizationException):
                call(token(''), item)
        with self.assertRaises(services.Refused):
            self.api.createExperiment(self.mallory, '', self.experiment())
        self.assertFalse(self.api.userHasAccess(self.mallory, run, 1))
        name = {ExperimentSearchFields.EXPERIMENT_NAME: 'ru'}
        self.assertEqual(len(self.api.searchExperiments(self.alice, '', '', name, -1, 0)), 1)
        self.assertEqual(self.api.searchExperiments(self.mallory, '', '', name, -1, 0), [])

    def test_run_stays_among_the_files_of_its_user(self):
        experiment = self.experiment()
        for folder in ('/etc', self.folder + '/mallory/run', self.folder + '/alice1/../mallory/run'):
            experiment.userConfigurationData.experimentDataDir = folder
            with self.assertRaises(services.Refused):
                self.api.createExperiment(self.alice, '', experiment)
        experiment.userConfigurationData.experimentDataDir = self.folder + '/alice1/run'
        self.assertTrue(self.api.createExperiment(self.alice, '', experiment))

    def test_only_a_saved_run_changes(self):
        run = self.api.createExperiment(self.alice, '', self.experiment())
        self.api.updateExperiment(self.alice, run, self.experiment(description='edited'))
        self.assertEqual(self.api.getExperiment(self.alice, run).description, 'edited')
        missing = UserFiles.objects.create(username='alice1', file_dpu='dp1', file_path=self.folder + '/gone')
        inputs = [InputDataObjectType(name='plus', type=DataType.URI, value=missing.file_dpu)]
        with self.assertRaises(services.Refused):
            self.api.updateExperiment(self.alice, run, self.experiment(experimentInputs=inputs))
        self.api.recordJob(run, 'VALIDATED')
        with self.assertRaises(services.Refused):
            self.api.updateExperiment(self.alice, run, self.experiment())

    def test_job_reports(self):
        run = self.api.createExperiment(self.alice, '', self.experiment())
        self.assertEqual(self.api.getJobStatuses(self.alice, run), {})
        self.api.recordJob(run, 'LAUNCHED', '7')
        self.api.recordJob(run, 'CANCELING')
        self.assertEqual(self.api.getJobStatuses(self.alice, run)['7'].jobState, JobState.ACTIVE)
        paths = [os.path.join(self.folder, 'alice1', name) for name in 'ab']
        for _ in range(2):  # a repeated report keeps the addresses
            self.api.recordJob(run, 'FAILED', '7', 'why', {'peaks': paths})
        experiment = self.api.getExperiment(self.alice, run)
        self.assertEqual(experiment.experimentStatus[0].state, ExperimentState.FAILED)
        self.assertEqual(experiment.errors[0].userFriendlyMessage, 'why')
        uris = experiment.experimentOutputs[0].value.split(',')
        self.assertEqual([self.api.getDataProduct(self.alice, uri).productName for uri in uris], ['a', 'b'])
        self.assertEqual(UserFiles.objects.count(), 2)
        with self.assertRaises(ObjectDoesNotExist):
            self.api.getDataProduct(self.mallory, uris[0])

    def test_copy_starts_afresh(self):
        run = self.api.createExperiment(self.alice, '', self.experiment())
        self.api.recordJob(run, 'COMPLETED', '7', '', {'peaks': [self.folder + '/alice1/a']})
        copy = self.api.getExperiment(self.alice, self.api.cloneExperiment(self.alice, run, 'copy', None))
        self.assertEqual(copy.experimentStatus[0].state, ExperimentState.CREATED)
        self.assertIsNone(copy.experimentOutputs[0].value)
        self.assertEqual(Run.objects.count(), 2)
