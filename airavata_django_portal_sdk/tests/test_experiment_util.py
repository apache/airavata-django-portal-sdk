from unittest.mock import Mock, patch

from django.conf import settings
from django.core.exceptions import PermissionDenied

from airavata_django_portal_sdk.experiment_util import api as experiment_util
from airavata_django_portal_sdk.tests.test_user_storage import BaseTestCase


class LaunchTests(BaseTestCase):

    def _launch(self, owner, data_dir):
        experiment = self.request.airavata_client.getExperiment.return_value
        experiment.userName = owner
        experiment.userConfigurationData.experimentDataDir = data_dir
        experiment.experimentInputs = []
        with patch.object(experiment_util, "user_storage") as user_storage:
            user_storage.create_user_dir.return_value = ("resource-id", "data-dir")
            try:
                experiment_util.launch(self.request, "experiment-id")
            finally:
                self.storage_used = user_storage.create_user_dir.called

    def test_owner_launches_for_the_first_time(self):
        self._launch(self.user.username, None)
        self.request.airavata_client.launchExperiment.assert_called_once()

    def test_other_users_do_not_launch_for_the_first_time(self):
        with self.assertRaises(PermissionDenied):
            self._launch("otheruser", None)
        self.assertFalse(self.storage_used)
        self.request.airavata_client.launchExperiment.assert_not_called()

    def test_other_users_launch_again(self):
        self._launch("otheruser", "data-dir")
        self.request.airavata_client.launchExperiment.assert_called_once()

    def test_launch_through_the_portals_jobsub_service(self):
        self.request.jobsub = Mock()
        self._launch(self.user.username, None)
        self.request.jobsub.launch.assert_called_once_with(
            self.request.authz_token, "experiment-id", settings.GATEWAY_ID)
        self.request.airavata_client.launchExperiment.assert_not_called()

    def test_cancel_through_the_portals_jobsub_service(self):
        arguments = (self.request.authz_token, "experiment-id", settings.GATEWAY_ID)
        experiment_util.cancel(self.request, "experiment-id")
        self.request.airavata_client.terminateExperiment.assert_called_once_with(*arguments)
        self.request.jobsub = Mock()
        experiment_util.cancel(self.request, "experiment-id")
        self.request.jobsub.cancel.assert_called_once_with(*arguments)
        self.request.airavata_client.terminateExperiment.assert_called_once()
