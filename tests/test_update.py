"""Tests for how `code/update.py` locates content, inspects it and chooses what the refresh re-assesses."""

import datetime

import dandi_cache_utils as dandi_cache
import pynwb
import pytest
import update

pytestmark = pytest.mark.ai_generated


@pytest.mark.parametrize(
    ("content_id", "path", "expected"),
    [
        # An asset of Dandiset 000971 that is only in its draft, not in its latest published version.
        (
            "006834d0-3279-4257-aa55-13eab9774ad8",
            "sub-97-257/sub-97-257_ses-FP-RR20-2019-05-03T10-39-17.nwb",
            "https://dandiarchive.s3.amazonaws.com/blobs/006/834/006834d0-3279-4257-aa55-13eab9774ad8",
        ),
        (
            "07cf233f-b71d-4775-b93c-060f3ddec2e2",
            "sub-818629/sub-818629_ses-20260109T103957_behavior+ophys.nwb.zarr",
            "https://dandiarchive.s3.amazonaws.com/zarr/07cf233f-b71d-4775-b93c-060f3ddec2e2/",
        ),
    ],
)
def test_content_url_is_named_by_content_id(content_id, path, expected):
    assert update.content_url(content_id=content_id, path=path) == expected


UNRESOLVED = {
    "error": (
        "retrieving asset information from the DANDI API: NotFoundError: No asset at path 'a.nwb' in version "
        "0.261013.1707."
    )
}

# Recorded for a Zarr store opened at the URL the DANDI API gave, which named nothing.
UNREAD_ZARR = {"error": "opening the NWB file: PathNotFoundError: nothing found at path ''"}

# Recorded, as `str(InspectorMessage)`, for a file whose video is a sibling asset a stream cannot see.
EXTERNAL_FILE_MESSAGE = (
    "InspectorMessage(\n"
    "    message=\"The external file 'video.mp4' does not exist. Please confirm the relative location to the"
    ' NWBFile.",\n'
    "    importance=<Importance.CRITICAL: 2>,\n"
    "    severity=<Severity.LOW: 1>,\n"
    "    check_function_name='check_image_series_external_file_valid',\n"
    "    object_type='ImageSeries',\n"
    "    object_name='video',\n"
    "    location='/acquisition/video',\n"
    "    file_path=None\n"
    ")"
)
SKIPPED_CHECK_FAILURE = {"messages": [EXTERNAL_FILE_MESSAGE]}


@pytest.mark.parametrize(
    ("messages", "limit", "expected"),
    [
        # Nothing was left unresolved, so the batch is the oldest-checked, as before.
        ({}, 2, ["old", "middle"]),
        # A content ID never opened comes first, however recently it was stamped.
        ({"new": UNRESOLVED}, 2, ["new", "old"]),
        # So does a Zarr store that was never read, because the URL it was opened at named nothing.
        ({"new": UNREAD_ZARR}, 2, ["new", "old"]),
        # Both kinds come ahead of everything that was assessed.
        ({"new": UNRESOLVED, "middle": UNREAD_ZARR}, 3, ["middle", "new", "old"]),
        # So does a file failed only by the check that is now skipped.
        ({"new": SKIPPED_CHECK_FAILURE}, 2, ["new", "old"]),
        # Or by that check among others, since its record no longer says what an inspection would.
        ({"new": {"messages": ["other", EXTERNAL_FILE_MESSAGE]}}, 2, ["new", "old"]),
        # All three kinds come ahead of everything that was assessed.
        ({"new": UNRESOLVED, "middle": SKIPPED_CHECK_FAILURE}, 3, ["middle", "new", "old"]),
        # Any other recorded reason is an assessment, and keeps its place.
        (
            {"new": {"error": "opening the NWB file: OSError: boom"}, "middle": {"messages": ["x"]}},
            2,
            ["old", "middle"],
        ),
        # The skipped check's words in an error, or another check's message, are an assessment too.
        (
            {
                "new": {
                    "error": "running the NWB Inspector: check_function_name='check_image_series_external_file_valid'"
                },
                "middle": {"messages": ["check_function_name='check_image_series_external_file_relative'"]},
            },
            2,
            ["old", "middle"],
        ),
        # The same words from another stage, or among inspector messages, are an assessment too.
        (
            {
                "new": {"error": "running the NWB Inspector: PathNotFoundError: nothing found at path ''"},
                "middle": {"messages": ["nothing found at path ''"]},
            },
            2,
            ["old", "middle"],
        ),
    ],
)
def test_select_refresh_takes_never_opened_first(messages, limit, expected):
    checked_at = {"old": "2026-01-01", "middle": "2026-06-01", "new": "2026-12-01"}

    batch = update.select_refresh(candidates=checked_at.keys(), checked_at=checked_at, messages=messages, limit=limit)

    assert batch == expected


def write_nwbfile_with_external_video(path, /):
    """Write an NWB file whose ImageSeries names a video beside it that does not exist, as when streamed."""
    nwbfile = pynwb.NWBFile(
        session_description="A session with an external video.",
        identifier="external-video",
        session_start_time=datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC),
    )
    nwbfile.add_acquisition(
        pynwb.image.ImageSeries(
            name="video", external_file=["video.mp4"], format="external", starting_frame=[0], rate=30.0, num_samples=1
        )
    )
    with pynwb.NWBHDF5IO(path, mode="w") as io:
        io.write(nwbfile)


@pytest.mark.parametrize(
    ("config", "expected"),
    [
        # The DANDI configuration alone reports the missing video, which is what failed these files.
        (dandi_cache.nwb.inspector_config, True),
        # This cache's configuration skips that check.
        (update.load_inspector_config, False),
    ],
)
def test_external_file_check_is_skipped(tmp_path, config, expected):
    path = tmp_path / "external_video.nwb"
    write_nwbfile_with_external_video(path)

    with pynwb.NWBHDF5IO(path, mode="r") as io:
        messages = dandi_cache.nwb.inspect_nwbfile_object(io.read(), config=config())
    reported = any(update.SKIPPED_CHECK_MESSAGE in message for message in messages)

    assert reported == expected
