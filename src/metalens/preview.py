"""In-window previews for common media file types."""

from pathlib import Path

from PySide6.QtCore import QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QImageReader, QMouseEvent, QPixmap, QResizeEvent
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer, QVideoFrame
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtPdf import QPdfDocument
from PySide6.QtPdfWidgets import QPdfView
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSlider,
    QStackedWidget,
    QStyle,
    QVBoxLayout,
    QWidget,
)

VIDEO_EXTENSIONS = frozenset(
    {".3gp", ".avi", ".m4v", ".mkv", ".mov", ".mp4", ".mpeg", ".mpg", ".webm", ".wmv"}
)


class ClickableSlider(QSlider):
    """Seek to the clicked track position while keeping standard drag behavior."""

    seek_requested = Signal(int)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        super().mousePressEvent(event)
        if (
            event.button() != Qt.MouseButton.LeftButton
            or self.maximum() <= self.minimum()
        ):
            return

        handle_length = self.style().pixelMetric(
            QStyle.PixelMetric.PM_SliderLength,
            None,
            self,
        )
        span = self.width() - handle_length
        if span <= 0:
            return

        position = event.position().toPoint().x() - handle_length // 2
        value = QStyle.sliderValueFromPosition(
            self.minimum(),
            self.maximum(),
            position,
            span,
            self.invertedAppearance(),
        )
        self.setValue(value)
        self.seek_requested.emit(value)


class FilePreviewWidget(QWidget):
    """Display an image, video, or PDF preview for the selected file."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.current_path: str | None = None
        self.preview_type = "empty"
        self._source_pixmap: QPixmap | None = None

        layout = QVBoxLayout(self)
        self.file_name_label = QLabel("Preview")
        self.file_name_label.setWordWrap(True)
        layout.addWidget(self.file_name_label)

        self.preview_stack = QStackedWidget()
        layout.addWidget(self.preview_stack, 1)

        self.message_label = QLabel("Select a file to preview it.")
        self.message_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.message_label.setWordWrap(True)
        self.preview_stack.addWidget(self.message_label)

        self.image_label = QLabel()
        self.image_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_stack.addWidget(self.image_label)

        self.pdf_document = QPdfDocument(self)
        self.pdf_document.statusChanged.connect(self._on_pdf_status_changed)
        self.pdf_view = QPdfView()
        self.pdf_view.setDocument(self.pdf_document)
        self.pdf_view.setPageMode(QPdfView.PageMode.MultiPage)
        self.pdf_view.setZoomMode(QPdfView.ZoomMode.FitToWidth)
        self.preview_stack.addWidget(self.pdf_view)

        self.video_widget = QVideoWidget()
        self.media_player = QMediaPlayer(self)
        self.audio_output = QAudioOutput(self)
        self.media_player.setAudioOutput(self.audio_output)
        self.media_player.setVideoOutput(self.video_widget)
        self.media_player.playbackStateChanged.connect(self._on_playback_state_changed)
        self.media_player.positionChanged.connect(self._on_position_changed)
        self.media_player.durationChanged.connect(self._on_duration_changed)
        self.media_player.errorOccurred.connect(self._on_media_error)
        self.video_widget.videoSink().videoFrameChanged.connect(
            self._on_video_frame_changed
        )
        self._preparing_first_frame = False
        self._first_frame_timer = QTimer(self)
        self._first_frame_timer.setSingleShot(True)
        self._first_frame_timer.setInterval(3000)
        self._first_frame_timer.timeout.connect(self._on_first_frame_timeout)

        self.video_page = QWidget()
        video_layout = QVBoxLayout(self.video_page)
        video_layout.addWidget(self.video_widget, 1)
        timeline_controls = QHBoxLayout()
        self.position_slider = ClickableSlider(Qt.Orientation.Horizontal)
        self.position_slider.setRange(0, 0)
        self.position_slider.sliderMoved.connect(self._seek_video)
        self.position_slider.seek_requested.connect(self._seek_video)
        timeline_controls.addWidget(self.position_slider, 1)
        self.time_label = QLabel("00:00 / 00:00")
        self.time_label.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        timeline_controls.addWidget(self.time_label)
        video_layout.addLayout(timeline_controls)

        video_controls = QHBoxLayout()
        video_controls.addStretch()
        self.skip_backward_button = QPushButton("-10s")
        self.skip_backward_button.setToolTip("Skip backward 10 seconds")
        self.skip_backward_button.clicked.connect(lambda: self._skip_video(-10_000))
        video_controls.addWidget(self.skip_backward_button)
        self.play_button = QPushButton("Play")
        self.play_button.clicked.connect(self._toggle_video_playback)
        video_controls.addWidget(self.play_button)
        self.skip_forward_button = QPushButton("+10s")
        self.skip_forward_button.setToolTip("Skip forward 10 seconds")
        self.skip_forward_button.clicked.connect(lambda: self._skip_video(10_000))
        video_controls.addWidget(self.skip_forward_button)
        video_controls.addStretch()
        video_layout.addLayout(video_controls)

        speed_controls = QHBoxLayout()
        speed_controls.addStretch()
        self.playback_speed_label = QLabel("Speed:")
        speed_controls.addWidget(self.playback_speed_label)
        self.playback_speed_selector = QComboBox()
        for label, rate in (
            ("0.5x", 0.5),
            ("0.75x", 0.75),
            ("1x", 1.0),
            ("1.25x", 1.25),
            ("1.5x", 1.5),
            ("2x", 2.0),
        ):
            self.playback_speed_selector.addItem(label, rate)
        self.playback_speed_selector.setCurrentIndex(2)
        self.playback_speed_selector.setToolTip("Playback speed")
        self.playback_speed_selector.setAccessibleName("Playback speed")
        self.playback_speed_selector.currentIndexChanged.connect(
            self._set_playback_speed
        )
        speed_controls.addWidget(self.playback_speed_selector)
        speed_controls.addStretch()
        video_layout.addLayout(speed_controls)
        self.preview_stack.addWidget(self.video_page)

    def show_file(self, path: str) -> None:
        """Display a preview when the selected file type is supported."""
        if path == self.current_path:
            return

        self.preview_type = "loading"
        self._stop_video()
        self.current_path = path
        self.file_name_label.setText(Path(path).name)
        extension = Path(path).suffix.casefold()

        if extension == ".pdf":
            self._show_pdf(path)
        elif extension in VIDEO_EXTENSIONS:
            self._show_video(path)
        elif self._show_image(path):
            return
        elif extension == ".pptx":
            self._show_message(
                "PowerPoint previews are not supported yet. "
                "Metadata is still available.",
                "unsupported",
            )
        else:
            self._show_message(
                f"No preview is available for {extension or 'this file type'}. "
                "Metadata is still available.",
                "unsupported",
            )

    def clear_preview(self) -> None:
        """Clear the current preview when no file is selected."""
        self.preview_type = "empty"
        self._stop_video()
        self.current_path = None
        self._source_pixmap = None
        self.file_name_label.setText("Preview")
        self.message_label.setText("Select a file to preview it.")
        self.preview_stack.setCurrentWidget(self.message_label)

    def _show_image(self, path: str) -> bool:
        reader = QImageReader(path)
        reader.setAutoTransform(True)
        if not reader.canRead():
            return False

        image_size = reader.size()
        if image_size.isValid():
            scaled_size = image_size.scaled(
                QSize(1600, 1200),
                Qt.AspectRatioMode.KeepAspectRatio,
            )
            if scaled_size != image_size:
                reader.setScaledSize(scaled_size)

        image = reader.read()
        if image.isNull():
            self._show_message("This image could not be previewed.", "error")
            return True

        self.preview_type = "image"
        self._source_pixmap = QPixmap.fromImage(image)
        self.preview_stack.setCurrentWidget(self.image_label)
        self._scale_image()
        return True

    def _show_pdf(self, path: str) -> None:
        self.preview_type = "pdf"
        error = self.pdf_document.load(path)
        if error != QPdfDocument.Error.None_:
            self._show_message("This PDF could not be previewed.", "error")
            return
        self.preview_stack.setCurrentWidget(self.pdf_view)

    def _show_video(self, path: str) -> None:
        self.preview_type = "video"
        self.position_slider.setRange(0, 0)
        self.time_label.setText("00:00 / 00:00")
        self.play_button.setText("Play")
        self.media_player.setSource(QUrl.fromLocalFile(path))
        self._set_playback_speed(self.playback_speed_selector.currentIndex())
        self.preview_stack.setCurrentWidget(self.video_page)
        self._preparing_first_frame = True
        self.audio_output.setMuted(True)
        self.play_button.setText("Loading...")
        self.play_button.setEnabled(False)
        self._first_frame_timer.start()
        self.media_player.play()

    def _show_message(self, message: str, preview_type: str) -> None:
        self.preview_type = preview_type
        self.message_label.setText(message)
        self.preview_stack.setCurrentWidget(self.message_label)

    def _stop_video(self) -> None:
        self._first_frame_timer.stop()
        self._preparing_first_frame = False
        self.audio_output.setMuted(False)
        self.play_button.setEnabled(True)
        self.media_player.stop()
        self.media_player.setSource(QUrl())
        self.position_slider.setRange(0, 0)
        self.position_slider.setValue(0)
        self.time_label.setText("00:00 / 00:00")

    def _scale_image(self) -> None:
        if self._source_pixmap is None or self.image_label.size().isEmpty():
            return
        self.image_label.setPixmap(
            self._source_pixmap.scaled(
                self.image_label.size(),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        )

    def _toggle_video_playback(self) -> None:
        if self.media_player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.media_player.pause()
        else:
            self.media_player.play()

    def _skip_video(self, offset: int) -> None:
        self._seek_video(self.position_slider.value() + offset)

    def _seek_video(self, position: int) -> None:
        position = max(self.position_slider.minimum(), position)
        position = min(position, self.position_slider.maximum())
        self.position_slider.setValue(position)
        self.media_player.setPosition(position)
        self._update_time_label(position)

    def _set_playback_speed(self, index: int) -> None:
        rate = self.playback_speed_selector.itemData(index)
        if rate is not None:
            self.media_player.setPlaybackRate(float(rate))

    def _on_playback_state_changed(
        self,
        state: QMediaPlayer.PlaybackState,
    ) -> None:
        if self._preparing_first_frame:
            self.play_button.setText("Loading...")
            return
        self.play_button.setText(
            "Pause" if state == QMediaPlayer.PlaybackState.PlayingState else "Play"
        )

    def _on_video_frame_changed(self, frame: QVideoFrame) -> None:
        if not self._preparing_first_frame or not frame.isValid():
            return
        self._preparing_first_frame = False
        self._first_frame_timer.stop()
        self.audio_output.setMuted(False)
        self.play_button.setEnabled(True)
        self.media_player.pause()

    def _on_first_frame_timeout(self) -> None:
        if not self._preparing_first_frame:
            return
        self._preparing_first_frame = False
        self.audio_output.setMuted(False)
        self.play_button.setEnabled(True)
        self.media_player.pause()

    def _on_position_changed(self, position: int) -> None:
        if not self.position_slider.isSliderDown():
            self.position_slider.setValue(position)
        self._update_time_label(position)

    def _on_duration_changed(self, duration: int) -> None:
        self.position_slider.setRange(0, duration)
        self._update_time_label(self.media_player.position())

    def _update_time_label(self, position: int) -> None:
        duration = self.position_slider.maximum()
        self.time_label.setText(
            f"{self._format_time(position)} / {self._format_time(duration)}"
        )

    @staticmethod
    def _format_time(milliseconds: int) -> str:
        total_seconds = max(0, milliseconds) // 1000
        hours, remainder = divmod(total_seconds, 3600)
        minutes, seconds = divmod(remainder, 60)
        if hours:
            return f"{hours}:{minutes:02d}:{seconds:02d}"
        return f"{minutes:02d}:{seconds:02d}"

    def _on_media_error(
        self,
        error: QMediaPlayer.Error,
        error_string: str,
    ) -> None:
        if error != QMediaPlayer.Error.NoError and self.preview_type == "video":
            self._first_frame_timer.stop()
            self._preparing_first_frame = False
            self.audio_output.setMuted(False)
            self.play_button.setEnabled(True)
            self._show_message(
                f"This video could not be played: {error_string}",
                "error",
            )

    def _on_pdf_status_changed(self, status: QPdfDocument.Status) -> None:
        if status == QPdfDocument.Status.Error and self.preview_type == "pdf":
            self._show_message("This PDF could not be previewed.", "error")

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        if self.preview_type == "image":
            self._scale_image()
