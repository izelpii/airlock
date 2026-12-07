"""
The directory tier of the import's dating, for folders NAMED with a date
(io_picture_import_workflow._date_in_folder_name), and the label a guessed
date is stored under (lib.utilities.resolve_master_datetime).

    python -m pytest test_folder_name_dates.py

An Apple Photos export is one folder per moment - "May 7, 2016", "Riverside Park -
Elm St, April 19, 2016" - and about one photo in ten in a real one had no
EXIF date. The import only understood YYYY/MM[/DD] folders, so those photos
fell to the filesystem tier and were dated the day they were copied; and that
date was then stored with the source label "directory", so nothing could find
them afterwards. Tested against such an export on 2026-11-15: 143 photos in
48 folders.
"""

import os
import sys
from datetime import datetime

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, 'workflows'))

from io_picture_import_workflow import (  # noqa: E402
    _date_in_folder_name, extract_date_from_directory_path, generate_new_filename,
)
from lib.utilities import resolve_master_datetime  # noqa: E402


def _ymd(name):
    d = _date_in_folder_name(name)
    return d and (d['year'], d['month'], d['day'])


@pytest.mark.parametrize('name, expected', [
    # Apple Photos moments, as exported
    ('May 7, 2016',                                         ('2016', '05', '07')),
    ('August 1, 2016',                                      ('2016', '08', '01')),
    ('December 31, 2008',                                   ('2008', '12', '31')),
    ('Springfield, IL - Oak Rd, June 16, 2016',             ('2016', '06', '16')),
    ('Lakeside International Airport - Harbor City, CA, May 12, 2016',
                                                            ('2016', '05', '12')),
    ('Ciudad del Lago, Provincia Norte - Calle Mayor, August 15, 2016',
                                                            ('2016', '08', '15')),
    # Other spellings of the same thing
    ('Dec 25, 2015',                                        ('2015', '12', '25')),
    ('Sept. 3 2017',                                        ('2017', '09', '03')),
    ('june 1st, 2016',                                      ('2016', '06', '01')),
    ('7 May 2016',                                          ('2016', '05', '07')),
    ('Wedding 12 Oct, 2019',                                ('2019', '10', '12')),
    ('2016-05-07',                                          ('2016', '05', '07')),
    ('Trip 2016_05_07',                                     ('2016', '05', '07')),
])
def test_recognised(name, expected):
    assert _ymd(name) == expected


@pytest.mark.parametrize('name', [
    'December 31, 1',          # Apple's name for a moment with no date
    'May 7, 1066',             # implausible year, by the same rule as every tier
    'February 30, 2016',       # no such day
    '05-07-2016',              # May 7 or July 5: not guessed
    'Birthday party',
    'Summer 2016',             # no day
    'May 2016',
    'May 7, 2016 - Lake',      # the date must END the name
    'Mayday 7, 2016',
    '1086',
    '',
])
def test_rejected(name):
    assert _date_in_folder_name(name) is None


def _path(tmp_path, *parts):
    d = tmp_path.joinpath(*parts[:-1])
    d.mkdir(parents=True, exist_ok=True)
    f = d / parts[-1]
    f.write_bytes(b'x')
    return str(f)


def test_a_photo_in_a_named_folder_gets_its_date(tmp_path):
    f = _path(tmp_path, 'samba', 'May 7, 2016', 'IMG_9455.JPG')
    assert extract_date_from_directory_path(f, str(tmp_path / 'samba')) == \
        {'year': '2016', 'month': '05', 'day': '07'}


def test_the_folder_nearest_the_file_wins(tmp_path):
    f = _path(tmp_path, 'May 1, 2016', 'Lake, May 3, 2016', 'IMG_1.JPG')
    assert extract_date_from_directory_path(f, str(tmp_path))['day'] == '03'


def test_the_source_folder_s_own_name_counts(tmp_path):
    """Importing "May 7, 2016" itself, rather than the folder holding it."""
    f = _path(tmp_path, 'May 7, 2016', 'IMG_1.JPG')
    assert extract_date_from_directory_path(f, str(tmp_path / 'May 7, 2016'))['day'] == '07'


def test_a_year_month_layout_still_comes_first(tmp_path):
    f = _path(tmp_path, '2015', '12', 'May 7, 2016', 'IMG_1.JPG')
    assert extract_date_from_directory_path(f, str(tmp_path)) == \
        {'year': '2015', 'month': '12', 'day': None}


def _resolve(f, source, exif=None):
    name, ts, source_label, obj = generate_new_filename(f, 'a' * 64, exif, source)
    master, master_label = resolve_master_datetime(
        f, exif, source_dir=source, date_source_hint=source_label, precomputed_datetime=obj)
    return name, source_label, master, master_label


def test_an_undated_photo_is_named_dated_and_filed_by_its_folder(tmp_path):
    f = _path(tmp_path, 'May 7, 2016', 'IMG_9455.JPG')
    name, label, master, master_label = _resolve(f, str(tmp_path))
    # The 14-digit prefix is also the Images/YYYY/MM/DD folder it is filed in.
    assert name.startswith('20160507120000-')
    assert (label, master, master_label) == ('directory', '2016-05-07T12:00:00', 'directory')


def test_an_embedded_date_still_wins_over_the_folder(tmp_path):
    f = _path(tmp_path, 'May 1, 2016', 'IMG_1786.JPG')
    exif = {'creation_date': '2016:05:01 20:33:21'}
    name, label, master, master_label = _resolve(f, str(tmp_path), exif)
    assert name.startswith('20160501203321-')
    assert (label, master_label) == ('exif', 'exif')


def test_a_blank_embedded_date_falls_to_the_folder(tmp_path):
    f = _path(tmp_path, 'August 1, 2016', 'IMG_0091.JPG')
    name, label, master, _ = _resolve(f, str(tmp_path), {'creation_date': '0000:00:00 00:00:00'})
    assert (label, master) == ('directory', '2016-08-01T12:00:00')


def test_a_file_timestamp_is_labelled_filesystem_not_directory(tmp_path):
    """The label is how a guessed date is found again; it must not claim a folder."""
    f = _path(tmp_path, 'Birthday party', 'IMG_1.JPG')
    name, label, master, master_label = _resolve(f, str(tmp_path))
    assert label == 'filesystem'
    assert master_label == 'filesystem'
    assert master.endswith('Z')      # tier 4's UTC time, as for any filesystem date
    assert name[:8] == datetime.fromtimestamp(os.stat(f).st_ctime).strftime('%Y%m%d')
