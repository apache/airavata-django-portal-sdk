import inspect

from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase, override_settings

from airavata_django_portal_sdk import services
from airavata_django_portal_sdk.plugin_local_jobsub.jobs import Jobsub
from airavata_django_portal_sdk.plugin_local_records.records import Records

LOCAL = 'airavata_django_portal_sdk.plugin_local_jobsub.jobs.Jobsub'


class ServicesTests(SimpleTestCase):

    def setUp(self):
        services.get.cache_clear()
        self.addCleanup(services.get.cache_clear)

    def test_calls_are_those_of_airavata(self):
        for service in (services.Records, services.Accounts, services.Groups, services.Profiles):
            for name in service.calls.split():
                self.assertTrue(name == 'recordJob' or hasattr(service.api, name), name)
        for name in services.Records.calls.split():
            if name != 'recordJob':
                self.assertEqual(list(inspect.signature(getattr(Records, name)).parameters),
                                 list(inspect.signature(getattr(services.Records.api, name)).parameters), name)

    def test_what_an_implementation_lacks(self):
        with self.assertRaisesMessage(TypeError, 'Half lacks cancel'):
            type('Half', (services.Jobsub,), {'launch': None})
        with self.assertRaises(services.NotSupported):
            Records().getStorageResource('token', 'id')

    @override_settings(DEFAULT_PORTAL_SERVICES={'jobsub': 'none.Such'}, PORTAL_SERVICES={'jobsub': LOCAL})
    def test_settings_choose(self):
        self.assertIsInstance(services.get('jobsub'), Jobsub)

    @override_settings(DEFAULT_PORTAL_SERVICES={'jobsub': LOCAL}, PORTAL_SERVICES={'jobsubs': LOCAL})
    def test_misspelt_service(self):
        with self.assertRaises(ImproperlyConfigured):
            services.get('jobsub')
