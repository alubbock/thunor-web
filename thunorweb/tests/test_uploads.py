import pathlib
import tempfile

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from thunorweb.models import HTSDataset, PlateFile

SINGLE_DRUG_WELLS = {
    'A01': {},
    'A02': {},
    'A03': {'drugA': 1e-7},
    'A04': {'drugA': 1e-6},
}

UNSUPPORTED_FILE = ('data.gz', b'\x1f\x8b\x08\x00' + bytes(16))


def plate_csv(wells):
    n_drugs = max(len(drugs) for drugs in wells.values())
    header = ['upid', 'well', 'cell.line', 'time', 'cell.count']
    for n in range(1, n_drugs + 1):
        header += [f'drug{n}', f'drug{n}.conc', f'drug{n}.units']

    rows = [header]
    for well, drugs in wells.items():
        padded = list(drugs.items()) + [('', 0)] * (n_drugs - len(drugs))
        for hours in (0, 24, 48):
            row = ['plate1', well, 'cell1', hours, 100 + hours * (3 - len(drugs))]
            for drug, dose in padded:
                row += [drug, dose, 'M']
            rows.append(row)

    return '\n'.join(','.join(map(str, row)) for row in rows)


class UploadTestCase(TestCase):
    def setUp(self):
        media_root = tempfile.TemporaryDirectory()
        self.addCleanup(media_root.cleanup)
        self.media_root = pathlib.Path(media_root.name)
        media_override = override_settings(MEDIA_ROOT=media_root.name)
        media_override.enable()
        self.addCleanup(media_override.disable)

        self.user = get_user_model().objects.create_user(
            email='test@example.com', password='test'
        )
        self.client.force_login(self.user)

    def create_dataset(self, name='test'):
        return HTSDataset.objects.create(name=name, owner=self.user)

    def upload(self, dataset, *files):
        response = self.client.post(
            reverse('thunorweb:ajax_upload_platefiles'),
            {
                'dataset_id': dataset.id,
                'file_field[]': [
                    SimpleUploadedFile(name, content) for name, content in files
                ],
            },
        )
        self.assertEqual(response.status_code, 200)
        return response.json()

    def stored_plate_files(self):
        return list(self.media_root.glob('plate-files/*'))

    def assert_rejected(self, name, content, message):
        dataset = self.create_dataset()

        response = self.upload(dataset, (name, content))

        self.assertIn(message, response['error'])
        self.assertFalse(PlateFile.objects.filter(dataset=dataset).exists())
        self.assertEqual(self.stored_plate_files(), [])


class TestUploadErrors(UploadTestCase):
    good_file = ('good.csv', plate_csv(SINGLE_DRUG_WELLS).encode())

    def test_error_before_file_is_stored(self):
        self.assert_rejected(*UNSUPPORTED_FILE, 'not supported')

    def test_error_after_file_is_stored(self):
        dataset = self.create_dataset()
        self.upload(dataset, self.good_file)
        stored = self.stored_plate_files()

        response = self.upload(dataset, self.good_file)

        self.assertIn('already exists', response['error'])
        self.assertEqual(PlateFile.objects.filter(dataset=dataset).count(), 1)
        self.assertEqual(self.stored_plate_files(), stored)

    def test_other_files_in_batch_are_imported(self):
        dataset = self.create_dataset()

        response = self.upload(dataset, UNSUPPORTED_FILE, self.good_file)

        self.assertEqual(response['errorkeys'], [0])
        self.assertEqual(PlateFile.objects.filter(dataset=dataset).count(), 1)
        self.assertEqual(len(self.stored_plate_files()), 1)
