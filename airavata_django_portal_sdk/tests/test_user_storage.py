import io
import os
import sys
import tempfile
import uuid
from unittest.mock import MagicMock, patch
from urllib.parse import urlparse

from airavata.model.data.replica.ttypes import (
    DataProductModel,
    DataProductType,
    DataReplicaLocationModel,
    ReplicaLocationCategory
)
from airavata.model.security.ttypes import AuthzToken
from django.conf import settings
from django.contrib.auth.models import User
from django.core.exceptions import SuspiciousFileOperation
from django.test import RequestFactory, TestCase, override_settings

from airavata_django_portal_sdk.user_storage import api as user_storage
from airavata_django_portal_sdk.user_storage.backends import (
    DjangoFileSystemProvider
)

GATEWAY_ID = 'test-gateway'


@override_settings(GATEWAY_ID=GATEWAY_ID)
class BaseTestCase(TestCase):

    def setUp(self):
        self.user = User.objects.create_user('testuser')
        self.factory = RequestFactory()
        # Dummy POST request
        self.request = self.factory.post('/upload', {})
        self.request.user = self.user
        self.request.airavata_client = MagicMock(name="airavata_client")
        self.product_uri = f"airavata-dp://{uuid.uuid4()}"
        self.request.airavata_client.registerDataProduct.return_value = \
            self.product_uri
        self.request.authz_token = AuthzToken(accessToken="dummy",
                                              claimsMap={'gatewayID': GATEWAY_ID,
                                                         'userName': self.user.username})


class ListExperimentDirTests(BaseTestCase):

    def _list_experiment_dir_of(self, owner):
        "List an experiment directory with two new files, return the token that registered them"
        auth_utils = MagicMock()
        with tempfile.TemporaryDirectory() as tmpdirname, \
                self.settings(GATEWAY_DATA_STORE_DIR=tmpdirname), \
                patch.dict(sys.modules, {"django_airavata.apps.auth.utils": auth_utils}):
            experiment_dir = os.path.join(tmpdirname, owner, "experiment")
            os.makedirs(experiment_dir)
            for name in ("output.txt", "error.txt"):
                with open(os.path.join(experiment_dir, name), 'w') as f:
                    f.write(name)
            experiment = self.request.airavata_client.getExperiment.return_value
            experiment.userName = owner
            experiment.userConfigurationData.experimentDataDir = experiment_dir
            user_storage.list_experiment_dir(self.request, "experiment-id")
        self.assertEqual(2, self.request.airavata_client.registerDataProduct.call_count)
        authz_token, data_product = self.request.airavata_client.registerDataProduct.call_args[0]
        self.assertEqual(owner, data_product.ownerName)
        return authz_token, auth_utils.get_service_account_authz_token

    def test_own_file_is_registered_by_the_user(self):
        authz_token, get_service_account_authz_token = self._list_experiment_dir_of(self.user.username)
        self.assertIs(self.request.authz_token, authz_token)
        get_service_account_authz_token.assert_not_called()

    def test_shared_file_is_registered_by_the_service_account(self):
        authz_token, get_service_account_authz_token = self._list_experiment_dir_of("otheruser")
        self.assertIs(get_service_account_authz_token.return_value, authz_token)
        get_service_account_authz_token.assert_called_once()


class ExperimentPathTests(BaseTestCase):

    def setUp(self):
        super().setUp()
        tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        settings_override = self.settings(GATEWAY_DATA_STORE_DIR=tmpdir.name)
        settings_override.enable()
        self.addCleanup(settings_override.disable)
        self.home = os.path.join(tmpdir.name, self.user.username)
        self.experiment_dir = os.path.join(self.home, "project", "experiment")
        os.makedirs(os.path.join(self.experiment_dir, "results", "nested"))
        os.makedirs(os.path.join(self.home, "project", "experiment-2"))
        experiment = self.request.airavata_client.getExperiment.return_value
        experiment.userName = self.user.username
        experiment.userConfigurationData.experimentDataDir = self.experiment_dir

    def _calls(self, path):
        return [
            lambda: user_storage.list_experiment_dir(self.request, "experiment-id", path),
            lambda: user_storage.listdir(self.request, path, experiment_id="experiment-id"),
            lambda: user_storage.dir_exists(self.request, path, experiment_id="experiment-id"),
            lambda: user_storage.delete_dir(self.request, path, experiment_id="experiment-id"),
        ]

    def test_paths_outside_of_the_experiment_dir_are_refused(self):
        for path in ("..", "../..", "results/../..", "results/nested/../../../experiment-2", "../experiment-2",
                     "/", self.home, self.experiment_dir + "-2", self.experiment_dir + "/../experiment-2"):
            for call in self._calls(path):
                with self.subTest(path=path), self.assertRaises(SuspiciousFileOperation):
                    call()
        self.assertTrue(os.path.isdir(os.path.join(self.home, "project", "experiment-2")))

    def test_paths_inside_of_the_experiment_dir_are_accepted(self):
        for path, names in (("", ["results"]), (".", ["results"]), ("results", ["nested"]), ("results/", ["nested"]),
                            ("results/../results", ["nested"]), ("results/nested", []),
                            (os.path.join(self.experiment_dir, "results"), ["nested"])):
            with self.subTest(path=path):
                directories, _ = user_storage.list_experiment_dir(self.request, "experiment-id", path)
                self.assertEqual(names, [directory['name'] for directory in directories])
                self.assertTrue(user_storage.dir_exists(self.request, path, experiment_id="experiment-id"))


class SaveTests(BaseTestCase):

    def test_save_with_defaults(self):
        "Test save with default name and content type"
        with tempfile.TemporaryDirectory() as tmpdirname, \
                self.settings(GATEWAY_DATA_STORE_DIR=tmpdirname,
                              GATEWAY_DATA_STORE_HOSTNAME="gateway.com"):
            # path is just the user directory in gateway storage
            path = os.path.join(tmpdirname, self.user.username)
            file = io.StringIO("Foo file")
            file.name = "foo.txt"
            data_product = user_storage.save(self.request, path, file)

            self.assertEqual(data_product.productUri, self.product_uri)
            self.request.airavata_client.registerDataProduct.\
                assert_called_once()
            args, kws = self.request.airavata_client.registerDataProduct.\
                call_args
            dp = args[1]
            self.assertEqual(self.user.username, dp.ownerName)
            self.assertEqual("foo.txt", dp.productName)
            self.assertEqual(DataProductType.FILE, dp.dataProductType)
            self.assertDictEqual({'mime-type': 'text/plain'},
                                 dp.productMetadata)
            self.assertEqual(1, len(dp.replicaLocations))
            self.assertEqual(f"{path}/{file.name}",
                             dp.replicaLocations[0].filePath)

    def test_save_with_name_and_content_type(self):
        "Test save with specified name and content type"
        # TODO: either change _Datastore to be created anew each time
        #       or create the _Datastore manually with the tmpdirname
        with tempfile.TemporaryDirectory() as tmpdirname, \
                self.settings(GATEWAY_DATA_STORE_DIR=tmpdirname,
                              GATEWAY_DATA_STORE_HOSTNAME="gateway.com"):
            # path is just the user directory in gateway storage
            path = os.path.join(tmpdirname, self.user.username)
            file = io.StringIO("Foo file")
            file.name = "foo.txt"
            data_product = user_storage.save(
                self.request, path, file, name="bar.txt",
                content_type="application/some-app")

            self.assertEqual(data_product.productUri, self.product_uri)
            self.request.airavata_client.registerDataProduct.\
                assert_called_once()
            args, kws = self.request.airavata_client.registerDataProduct.\
                call_args
            dp = args[1]
            self.assertEqual(self.user.username, dp.ownerName)
            self.assertEqual("bar.txt", dp.productName)
            self.assertEqual(DataProductType.FILE, dp.dataProductType)
            self.assertDictEqual({'mime-type': 'application/some-app'},
                                 dp.productMetadata)
            self.assertEqual(1, len(dp.replicaLocations))
            self.assertEqual(f"{path}/bar.txt",
                             dp.replicaLocations[0].filePath)

    def test_save_with_unknown_text_file_type(self):
        "Test save with unknown file ext for text file"
        with tempfile.TemporaryDirectory() as tmpdirname, \
                self.settings(GATEWAY_DATA_STORE_DIR=tmpdirname,
                              GATEWAY_DATA_STORE_HOSTNAME="gateway.com"):
            path = os.path.join(
                tmpdirname, "foo.someext")
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, 'w') as f:
                f.write("Some Unicode text")
            with open(path, 'r') as f:
                dp = user_storage.save(
                    self.request, "some/path", f,
                    content_type="application/octet-stream")
                # Make sure that the file contents are tested to see if text
                self.assertDictEqual({'mime-type': 'text/plain'},
                                     dp.productMetadata)

    def test_save_with_unknown_binary_file_type(self):
        "Test save with unknown file ext for binary file"
        with tempfile.TemporaryDirectory() as tmpdirname, \
                self.settings(GATEWAY_DATA_STORE_DIR=tmpdirname,
                              GATEWAY_DATA_STORE_HOSTNAME="gateway.com"):
            path = os.path.join(
                tmpdirname, "foo.someext")
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, 'wb') as f:
                f.write(bytes(range(256)))
            with open(path, 'rb') as f:
                dp = user_storage.save(
                    self.request, "some/path", f,
                    content_type="application/octet-stream")
                # Make sure that DID NOT determine file contents are text
                self.assertDictEqual({'mime-type': 'application/octet-stream'},
                                     dp.productMetadata)


class CopyInputFileUploadTests(BaseTestCase):
    def test_copy_input_file_upload(self):
        "Test copy input file upload copies data product"
        with tempfile.TemporaryDirectory() as tmpdirname, \
                self.settings(GATEWAY_DATA_STORE_DIR=tmpdirname,
                              GATEWAY_DATA_STORE_HOSTNAME="gateway.com"):
            # path is just the user directory in gateway storage
            source_path = os.path.join(
                tmpdirname, self.user.username, "foo.ext")
            os.makedirs(os.path.dirname(source_path))
            with open(source_path, 'wb') as f:
                f.write(b"123")

            data_product = DataProductModel()
            data_product.productUri = f"airavata-dp://{uuid.uuid4()}"
            data_product.gatewayId = GATEWAY_ID
            data_product.ownerName = self.user.username
            data_product.productName = "foo.ext"
            data_product.dataProductType = DataProductType.FILE
            data_product.productMetadata = {
                'mime-type': 'application/some-app'
            }
            replica_category = ReplicaLocationCategory.GATEWAY_DATA_STORE
            replica_path = f"file://gateway.com:{source_path}"
            data_product.replicaLocations = [
                DataReplicaLocationModel(
                    filePath=replica_path,
                    replicaLocationCategory=replica_category)]

            data_product_copy = user_storage._copy_input_file(
                self.request, data_product)

            self.request.airavata_client.registerDataProduct.\
                assert_called_once()
            self.assertIsNot(data_product_copy, data_product)
            self.assertNotEqual(data_product_copy.productUri,
                                data_product.productUri)
            self.assertDictEqual(data_product_copy.productMetadata,
                                 data_product.productMetadata)
            self.assertEqual(data_product_copy.productName,
                             data_product.productName)
            self.assertEqual(data_product_copy.dataProductType,
                             data_product.dataProductType)
            replica_copy_path = data_product_copy.replicaLocations[0].filePath
            self.assertNotEqual(replica_copy_path, replica_path)
            replica_copy_filepath = urlparse(replica_copy_path).path
            self.assertEqual(
                os.path.dirname(replica_copy_filepath),
                os.path.join(tmpdirname, self.user.username, "tmp"),
                msg="Verify input file copied to user's tmp dir")


class ListDirTests(BaseTestCase):
    def test_listdir(self):
        "Verify basic listdir functionality"
        with tempfile.TemporaryDirectory() as tmpdirname, \
                self.settings(GATEWAY_DATA_STORE_DIR=tmpdirname,
                              GATEWAY_DATA_STORE_HOSTNAME="gateway.com"):
            # create test file
            test_file_path = os.path.join(
                tmpdirname, self.user.username, "foo.ext")
            os.makedirs(os.path.dirname(test_file_path))
            with open(test_file_path, 'wb') as f:
                f.write(b"123")
            # create test directory
            os.makedirs(os.path.join(tmpdirname, self.user.username, "testdir"))

            dirs, files = user_storage.listdir(self.request, "")
            self.assertEqual(len(dirs), 1)
            self.assertEqual("testdir", dirs[0]["name"])
            self.assertEqual(len(files), 1)
            self.assertEqual("foo.ext", files[0]["name"])

    def test_listdir_broken_symlink(self):
        "Test that broken symlinks are ignored"
        with tempfile.TemporaryDirectory() as tmpdirname, \
                self.settings(GATEWAY_DATA_STORE_DIR=tmpdirname,
                              GATEWAY_DATA_STORE_HOSTNAME="gateway.com"):
            # create test file
            test_file_path = os.path.join(
                tmpdirname, self.user.username, "foo.ext")
            os.makedirs(os.path.dirname(test_file_path))
            with open(test_file_path, 'wb') as f:
                f.write(b"123")
            # create test directory
            os.makedirs(os.path.join(tmpdirname, self.user.username, "testdir"))
            # create broken symlink
            not_existent = os.path.join("path", "does", "not", "exist")
            self.assertFalse(os.path.exists(not_existent))
            os.symlink(not_existent, os.path.join(tmpdirname, self.user.username, "broken-symlink"))
            self.assertIn("broken-symlink", os.listdir(os.path.join(tmpdirname, self.user.username)))
            # os.path.exists returns False for broken symbolic link
            self.assertFalse(os.path.exists(os.path.join(tmpdirname, self.user.username, "broken-symlink")))

            dirs, files = user_storage.listdir(self.request, "")
            # verify test file and directory are returned, but not broken-symlink
            self.assertEqual(len(dirs), 1)
            self.assertEqual("testdir", dirs[0]["name"])
            self.assertEqual(len(files), 1)
            self.assertEqual("foo.ext", files[0]["name"])
        pass


class ExistsTests(BaseTestCase):
    def test_user_storage_configured(self):
        "Verify USER_STORAGES lookup find provider and checks existence"
        storage_resource_id = "my_storage_resource_id"
        with tempfile.TemporaryDirectory() as tmpdirname, \
                self.settings(
                    USER_STORAGES={
                        'default': {
                            'STORAGE_RESOURCE_ID': storage_resource_id,
                            'BACKEND': 'airavata_django_portal_sdk.user_storage.backends.DjangoFileSystemProvider',
                            'OPTIONS': {
                                'directory': tmpdirname,
                            }
                        }
                    },
        ):
            # create test file
            test_file_path = os.path.join(
                tmpdirname, self.user.username, "foo.ext")
            os.makedirs(os.path.dirname(test_file_path))
            with open(test_file_path, 'wb') as f:
                f.write(b"123")

            data_product = DataProductModel()
            data_product.productUri = f"airavata-dp://{uuid.uuid4()}"
            data_product.gatewayId = GATEWAY_ID
            data_product.ownerName = self.user.username
            data_product.productName = "foo.ext"
            data_product.dataProductType = DataProductType.FILE
            data_product.productMetadata = {
                'mime-type': 'application/some-app'
            }
            replica_category = ReplicaLocationCategory.GATEWAY_DATA_STORE
            replica_path = f"file://gateway.com:{test_file_path}"
            data_product.replicaLocations = [
                DataReplicaLocationModel(
                    filePath=replica_path,
                    replicaLocationCategory=replica_category,
                    storageResourceId=storage_resource_id)]

            exists = user_storage.exists(self.request, data_product)
            self.assertTrue(exists)

    def test_default_storage(self):
        "Verify USER_STORAGES lookup returns 'default' one when no exact match"
        default_storage_resource_id = "my_storage_resource_id"
        non_default_storage_resource_id = "new_storage_resource_id"
        with tempfile.TemporaryDirectory() as tmpdirname, \
                self.settings(
                    USER_STORAGES={
                        'default': {
                            # Only the default storage resource id is configured
                            'STORAGE_RESOURCE_ID': default_storage_resource_id,
                            'BACKEND': 'airavata_django_portal_sdk.user_storage.backends.DjangoFileSystemProvider',
                            'OPTIONS': {
                                'directory': tmpdirname,
                            }
                        }
                    },
        ):
            # create test file
            test_file_path = os.path.join(
                tmpdirname, self.user.username, "foo.ext")
            os.makedirs(os.path.dirname(test_file_path))
            with open(test_file_path, 'wb') as f:
                f.write(b"123")

            data_product = DataProductModel()
            data_product.productUri = f"airavata-dp://{uuid.uuid4()}"
            data_product.gatewayId = GATEWAY_ID
            data_product.ownerName = self.user.username
            data_product.productName = "foo.ext"
            data_product.dataProductType = DataProductType.FILE
            data_product.productMetadata = {
                'mime-type': 'application/some-app'
            }
            replica_category = ReplicaLocationCategory.GATEWAY_DATA_STORE
            replica_path = f"file://gateway.com:{test_file_path}"
            data_product.replicaLocations = [
                DataReplicaLocationModel(
                    filePath=replica_path,
                    replicaLocationCategory=replica_category,
                    storageResourceId=non_default_storage_resource_id)]

            # Make sure that gateway is configured for old_storage_resource_id
            # and the data product is for new_storage_resource_id
            self.assertEqual(default_storage_resource_id, settings.USER_STORAGES['default']['STORAGE_RESOURCE_ID'])
            self.assertEqual(non_default_storage_resource_id, data_product.replicaLocations[0].storageResourceId)
            self.assertNotEqual(default_storage_resource_id, non_default_storage_resource_id)

            exists = user_storage.exists(self.request, data_product)
            self.assertTrue(exists)


class SaveInputFileTests(BaseTestCase):
    def test_save_input_file_duplicated_name(self):
        "Test saving two input files with the same name"
        with tempfile.TemporaryDirectory() as tmpdirname, \
                self.settings(GATEWAY_DATA_STORE_DIR=tmpdirname,
                              GATEWAY_DATA_STORE_HOSTNAME="gateway.com"):
            file = io.StringIO("Foo file")
            file.name = "foo.txt"
            user_storage.save_input_file(self.request, file)
            file.seek(0)
            # Save it again
            user_storage.save_input_file(self.request, file)

            self.assertEqual(2, self.request.airavata_client.registerDataProduct.call_count)

            args1, _ = self.request.airavata_client.registerDataProduct.call_args_list[0]
            dp1 = args1[1]
            args2, _ = self.request.airavata_client.registerDataProduct.call_args_list[1]
            dp2 = args2[1]

            # Both files should have the same productName, even though the second
            # was renamed on the filesystem to avoid collision
            self.assertEqual("foo.txt", dp1.productName)
            self.assertEqual("foo.txt", dp2.productName)
            self.assertEqual(1, len(dp1.replicaLocations))
            self.assertEqual(1, len(dp2.replicaLocations))
            # First file should be saved to the fs with the original name
            self.assertEqual("foo.txt", os.path.basename(dp1.replicaLocations[0].filePath))
            self.assertNotEqual(dp1.replicaLocations[0].filePath, dp2.replicaLocations[0].filePath)
            # Check that the saved location was renamed to not conflict with the first upload
            self.assertTrue(os.path.basename(dp2.replicaLocations[0].filePath).startswith("foo_"))


class DjangoFileSystemProviderTests(TestCase):

    def test_existing_directory_is_returned(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = os.path.join(directory, 'testuser', 'run')
            os.makedirs(folder)
            token = AuthzToken(accessToken='', claimsMap={'userName': 'testuser'})
            provider = DjangoFileSystemProvider(token, 'resource', context={}, directory=directory)
            self.assertEqual(provider.create_dirs('run'), ('resource', folder))
