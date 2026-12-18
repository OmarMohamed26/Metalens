"""Tests for file preview selection and unsupported-format messaging."""

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPdfWriter
from PySide6.QtMultimedia import QVideoFrame
from PySide6.QtPdfWidgets import QPdfView
from pytestqt.qtbot import QtBot

from metalens.preview import FilePreviewWidget


def test_image_file_is_displayed_in_preview(qtbot: QtBot, tmp_path) -> None:
    image_path = tmp_path / "preview.png"
    image = QImage(32, 24, QImage.Format.Format_RGB32)
    image.fill(QColor("red"))
    assert image.save(str(image_path))

    preview = FilePreviewWidget()
    qtbot.addWidget(preview)

    preview.show_file(str(image_path))

    assert preview.preview_type == "image"
    assert preview.current_path == str(image_path)
    assert preview.preview_stack.currentWidget() is preview.image_label
    assert preview.image_label.pixmap() is not None


def test_pdf_file_is_displayed_in_pdf_view(qtbot: QtBot, tmp_path) -> None:
    pdf_path = tmp_path / "preview.pdf"
    writer = QPdfWriter(str(pdf_path))
    painter = QPainter(writer)
    painter.drawText(100, 100, "Preview")
    painter.end()

    preview = FilePreviewWidget()
    qtbot.addWidget(preview)

    preview.show_file(str(pdf_path))

    assert preview.preview_type == "pdf"
    assert preview.preview_stack.currentWidget() is preview.pdf_view
    assert preview.pdf_document.pageCount() == 1


def test_pdf_view_updates_during_resize(
    qtbot: QtBot,
    tmp_path,
) -> None:
    pdf_path = tmp_path / "preview.pdf"
    writer = QPdfWriter(str(pdf_path))
    painter = QPainter(writer)
    painter.drawText(100, 100, "Preview")
    painter.end()
    preview = FilePreviewWidget()
    qtbot.addWidget(preview)
    preview.resize(600, 400)
    preview.show_file(str(pdf_path))
    preview.show()
    qtbot.waitUntil(preview.pdf_view.updatesEnabled)

    preview.resize(700, 450)
    preview.resize(800, 500)

    assert preview.pdf_view.updatesEnabled()
    assert preview.pdf_view.zoomMode() == QPdfView.ZoomMode.FitToWidth


def test_video_file_opens_video_player(qtbot: QtBot, tmp_path) -> None:
    video_path = tmp_path / "clip.mp4"
    video_path.write_bytes(b"")
    preview = FilePreviewWidget()
    qtbot.addWidget(preview)

    preview.show_file(str(video_path))

    assert preview.preview_type == "video"
    assert preview.preview_stack.currentWidget() is preview.video_page


def test_video_shows_first_frame_and_pauses_after_loading(
    qtbot: QtBot,
    tmp_path,
) -> None:
    video_path = tmp_path / "clip.mp4"
    video_path.write_bytes(b"")
    preview = FilePreviewWidget()
    qtbot.addWidget(preview)

    preview.show_file(str(video_path))

    assert preview.audio_output.isMuted()
    assert not preview.play_button.isEnabled()
    image = QImage(32, 24, QImage.Format.Format_RGB32)
    image.fill(QColor("red"))
    preview.video_widget.videoSink().setVideoFrame(QVideoFrame(image))

    assert not preview.audio_output.isMuted()
    assert preview.play_button.isEnabled()
    assert not preview._preparing_first_frame


def test_video_timeline_click_seeks_and_displays_time(qtbot: QtBot) -> None:
    preview = FilePreviewWidget()
    qtbot.addWidget(preview)
    preview._on_duration_changed(120_000)
    preview._on_position_changed(60_000)
    preview.preview_stack.setCurrentWidget(preview.video_page)
    preview.resize(600, 300)
    preview.show()
    qtbot.waitUntil(lambda: preview.position_slider.width() > 100)
    controls_center = (
        preview.skip_backward_button.geometry().left()
        + preview.skip_forward_button.geometry().right()
    ) / 2
    assert abs(controls_center - preview.video_page.width() / 2) <= 3
    speed_controls_center = (
        preview.playback_speed_label.geometry().left()
        + preview.playback_speed_selector.geometry().right()
    ) / 2
    assert abs(speed_controls_center - preview.video_page.width() / 2) <= 3
    requested_positions: list[int] = []
    preview.position_slider.seek_requested.connect(requested_positions.append)

    assert preview.time_label.text() == "01:00 / 02:00"
    qtbot.mouseClick(
        preview.position_slider,
        Qt.MouseButton.LeftButton,
        pos=QPoint(
            preview.position_slider.width() // 2,
            preview.position_slider.height() // 2,
        ),
    )

    assert len(requested_positions) == 1
    assert abs(requested_positions[0] - 60_000) < 5_000


def test_video_skip_buttons_and_playback_speed(qtbot: QtBot) -> None:
    preview = FilePreviewWidget()
    qtbot.addWidget(preview)
    preview._on_duration_changed(120_000)
    preview._on_position_changed(30_000)

    preview.skip_forward_button.click()

    assert preview.position_slider.value() == 40_000
    assert preview.time_label.text() == "00:40 / 02:00"

    preview._on_position_changed(5_000)
    preview.skip_backward_button.click()
    assert preview.position_slider.value() == 0

    preview._on_position_changed(115_000)
    preview.skip_forward_button.click()
    assert preview.position_slider.value() == 120_000

    preview.playback_speed_selector.setCurrentText("1.5x")

    assert preview.media_player.playbackRate() == 1.5


def test_powerpoint_file_shows_unavailable_preview_message(
    qtbot: QtBot,
    tmp_path,
) -> None:
    powerpoint_path = tmp_path / "slides.pptx"
    powerpoint_path.write_bytes(b"")
    preview = FilePreviewWidget()
    qtbot.addWidget(preview)

    preview.show_file(str(powerpoint_path))

    assert preview.preview_type == "unsupported"
    assert "PowerPoint previews are not supported yet" in preview.message_label.text()
    assert preview.preview_stack.currentWidget() is preview.message_label


def test_clearing_preview_restores_placeholder(qtbot: QtBot) -> None:
    preview = FilePreviewWidget()
    qtbot.addWidget(preview)
    preview.message_label.setText("An unavailable format.")

    preview.clear_preview()

    assert preview.preview_type == "empty"
    assert preview.current_path is None
    assert preview.message_label.text() == "Select a file to preview it."
    assert preview.preview_stack.currentWidget() is preview.message_label
