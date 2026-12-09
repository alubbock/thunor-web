import io

import h5py
import pandas as pd
import thunor.io
from django.core.files.base import ContentFile
from django.urls import reverse

from thunorweb.hdf_reader import HDF_UNREADABLE_MESSAGE
from thunorweb.models import (
    HTSDatasetFile,
    PlateFile,
    Well,
    WellDrug,
    WellMeasurement,
)
from thunorweb.plate_parsers import HDF_INVALID_CONTENTS_MESSAGE
from thunorweb.tests.test_uploads import SINGLE_DRUG_WELLS, UploadTestCase, plate_csv

COMBINATION_WELLS = {
    **SINGLE_DRUG_WELLS,
    'A05': {'drugA': 1e-7, 'drugB': 2e-7},
    'A06': {'drugA': 1e-6, 'drugB': 2e-6},
}


def hdf_bytes(wells):
    df_data = thunor.io.read_vanderbilt_hts(io.StringIO(plate_csv(wells)), sep=',')
    buffer = io.BytesIO()
    thunor.io.write_hdf(df_data, buffer)
    return buffer.getvalue()


def invalid_hdf_bytes(corrupt):
    df_data = thunor.io._read_hdf_unstacked(hdf_bytes(COMBINATION_WELLS))
    corrupt(df_data)
    buffer = io.BytesIO()
    thunor.io.write_hdf(df_data, buffer)
    return buffer.getvalue()


def drop_plate_column(df_data):
    df_data.doses = df_data.doses.drop(columns='plate')


def drop_value_column(df_data):
    df_data.assays = df_data.assays.drop(columns='value')


def text_well_numbers(df_data):
    df_data.doses['well_num'] = 'x'


def huge_well_numbers(df_data):
    df_data.doses['well_num'] = 10**6


def numeric_timepoints(df_data):
    df_data.assays.index = df_data.assays.index.set_levels(
        range(len(df_data.assays.index.levels[2])), level='timepoint'
    )


def duplicate_wells(df_data):
    df_data.doses = pd.concat([df_data.doses] * 2)


def legacy_hdf_bytes():
    buffer = io.BytesIO()
    with h5py.File(buffer, 'w') as hdf:
        hdf.create_group('doses').attrs['pandas_type'] = 'frame'
    return buffer.getvalue()


class HdfTestCase(UploadTestCase):
    def download_hdf(self, dataset):
        response = self.client.get(
            reverse('thunorweb:download_dataset_hdf5', args=[dataset.id])
        )
        self.assertEqual(response.status_code, 200)
        cached = HTSDatasetFile.objects.get(dataset=dataset, file_type='dataset_hdf5')
        with cached.file.open('rb') as f:
            return f.read()


class TestHdfRoundTrip(HdfTestCase):
    @staticmethod
    def wells(dataset):
        return sorted(
            Well.objects.filter(plate__dataset=dataset).values_list(
                'plate__name', 'well_num', 'cell_line__name'
            ),
            key=str,
        )

    @staticmethod
    def well_drugs(dataset):
        return sorted(
            WellDrug.objects.filter(well__plate__dataset=dataset).values_list(
                'well__plate__name', 'well__well_num', 'drug__name', 'dose'
            )
        )

    @staticmethod
    def measurements(dataset):
        return pd.DataFrame(
            WellMeasurement.objects.filter(well__plate__dataset=dataset).values_list(
                'well__plate__name', 'well__well_num', 'assay', 'timepoint', 'value'
            )
        ).sort_values([0, 1, 2, 3], ignore_index=True)

    def assert_round_trip(self, content):
        original = self.create_dataset('original')
        self.assertNotIn('error', self.upload(original, ('original.h5', content)))

        copy = self.create_dataset('copy')
        download = self.download_hdf(original)
        self.assertNotIn('error', self.upload(copy, ('download.h5', download)))

        self.assertGreater(len(self.measurements(original)), 0)
        self.assertEqual(self.wells(copy), self.wells(original))
        self.assertEqual(self.well_drugs(copy), self.well_drugs(original))
        pd.testing.assert_frame_equal(
            self.measurements(copy), self.measurements(original)
        )
        return copy

    def test_single_drug_dataset(self):
        self.assert_round_trip(hdf_bytes(SINGLE_DRUG_WELLS))

    def test_drug_combination_dataset(self):
        copy = self.assert_round_trip(hdf_bytes(COMBINATION_WELLS))
        self.assertEqual(
            WellDrug.objects.filter(well__plate__dataset=copy, order=1).count(), 2
        )


class TestHdfDownloadCache(HdfTestCase):
    def assert_only_current_download(self, dataset):
        stored = [p.name for p in self.media_root.glob('downloads/*')]
        current = HTSDatasetFile.objects.get(dataset=dataset).file.name
        self.assertEqual([f'downloads/{name}' for name in stored], [current])

    def test_protocol_1_download_is_regenerated(self):
        dataset = self.create_dataset()
        self.upload(dataset, ('data.h5', hdf_bytes(SINGLE_DRUG_WELLS)))
        old = HTSDatasetFile(
            dataset=dataset, file_type='dataset_hdf5', file_type_protocol=1
        )
        old.file.save('downloads/old.h5', ContentFile(legacy_hdf_bytes()))

        download = self.download_hdf(dataset)

        old.refresh_from_db()
        self.assertEqual(old.file_type_protocol, 2)
        self.assertIsNotNone(thunor.io.read_hdf(io.BytesIO(download)))
        self.assert_only_current_download(dataset)

    def test_regenerated_download_replaces_previous_file(self):
        dataset = self.create_dataset()
        self.upload(dataset, ('data.h5', hdf_bytes(SINGLE_DRUG_WELLS)))
        self.download_hdf(dataset)
        dataset.save()

        self.download_hdf(dataset)

        self.assert_only_current_download(dataset)


class TestHdfUploadErrors(HdfTestCase):
    def test_legacy_file(self):
        self.assert_rejected('old.h5', legacy_hdf_bytes(), HDF_UNREADABLE_MESSAGE)

    def test_corrupt_file(self):
        content = hdf_bytes(SINGLE_DRUG_WELLS)[:4096]
        self.assert_rejected('corrupt.h5', content, HDF_UNREADABLE_MESSAGE)

    def test_invalid_contents(self):
        for corrupt in (
            drop_plate_column,
            drop_value_column,
            text_well_numbers,
            huge_well_numbers,
            numeric_timepoints,
            duplicate_wells,
        ):
            with self.subTest(corrupt.__name__):
                with self.assertLogs('thunorweb.plate_parsers', 'ERROR'):
                    self.assert_rejected(
                        'invalid.h5',
                        invalid_hdf_bytes(corrupt),
                        HDF_INVALID_CONTENTS_MESSAGE,
                    )

    def test_failed_file_does_not_affect_next_in_batch(self):
        dataset = self.create_dataset()

        with self.assertLogs('thunorweb.plate_parsers', 'ERROR'):
            response = self.upload(
                dataset,
                ('invalid.h5', invalid_hdf_bytes(duplicate_wells)),
                ('good.h5', hdf_bytes(SINGLE_DRUG_WELLS)),
            )

        self.assertEqual(response['errorkeys'], [0])
        self.assertEqual(PlateFile.objects.filter(dataset=dataset).count(), 1)
