import json
import os
import tempfile
from datetime import timedelta
from io import StringIO

from django.conf import settings
from django.contrib.admin.models import DELETION, LogEntry
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from thunorweb.models import HTSDataset


class TestPurge(TestCase):
    def setUp(self):
        tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(tmp_dir.cleanup)
        static_root, bundle_dir, media_root = (
            os.path.join(tmp_dir.name, name) for name in ('static', 'bundles', 'media')
        )
        self.upload_dir = os.path.join(media_root, 'plate-files')
        for path in (static_root, bundle_dir, self.upload_dir):
            os.makedirs(path)

        stats_file = os.path.join(static_root, 'webpack-stats.json')
        with open(stats_file, 'w') as f:
            json.dump({'status': 'done', 'chunks': {}}, f)

        overrides = override_settings(
            STATIC_ROOT=static_root,
            STATICFILES_DIRS=(bundle_dir,),
            MEDIA_ROOT=media_root,
            WEBPACK_LOADER={'DEFAULT': {'STATS_FILE': stats_file}},
        )
        overrides.enable()
        self.addCleanup(overrides.disable)

    def _purge(self):
        call_command('thunor_purge', stdout=StringIO())

    def test_expired_dataset_is_deleted_and_logged(self):
        owner = get_user_model().objects.create_user(email='purge@example.com')
        expired = timezone.now() - timedelta(days=settings.DATASET_RETENTION_DAYS + 1)
        old = HTSDataset.objects.create(owner=owner, name='old', deleted_date=expired)
        recent = HTSDataset.objects.create(
            owner=owner, name='recent', deleted_date=timezone.now()
        )

        self._purge()

        self.assertQuerySetEqual(HTSDataset.objects.all(), [recent])
        entry = LogEntry.objects.get(action_flag=DELETION)
        self.assertEqual(entry.object_id, str(old.id))

    def test_stale_upload_is_deleted_and_logged(self):
        path = os.path.join(self.upload_dir, 'stale.csv')
        open(path, 'w').close()
        age = timedelta(days=settings.NON_DATASET_UPLOAD_RETENTION_DAYS + 2)
        mtime = (timezone.now() - age).timestamp()
        os.utime(path, (mtime, mtime))

        self._purge()

        self.assertFalse(os.path.exists(path))
        entry = LogEntry.objects.get(action_flag=DELETION)
        self.assertEqual(entry.object_repr, path)
