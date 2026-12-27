"""Превращает обычное видео в видео из символов (ASCII).

Окно:            python ascii_video.py
Командная строка: python ascii_video.py video.mp4 -o result.mp4 --cols 120
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

import numpy as np
from PySide6.QtCore import Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QFont, QFontMetricsF, QImage, QPainter, QPixmap
from PySide6.QtWidgets import (
    QApplication, QColorDialog, QComboBox, QFileDialog, QFormLayout, QHBoxLayout,
    QLabel, QMainWindow, QMessageBox, QProgressBar, QPushButton, QSlider, QVBoxLayout, QWidget,
)

# Наборы идут от тёмного к светлому.
CHARSETS = {
    "Классика":
        " .'`^\",:;Il!i><~+_-?][}{1)(|\\/tfjrxnuvczXYUJCLQ0OZmwqpdbkhao*#MW&8%B@$",
    "Простой": " .:-=+*#%@",
    "Нули и единицы": " 01",
    "Блоки": " ░▒▓█",
}
DEFAULT_CHARSET = next(iter(CHARSETS))
ASPECTS = {"Как в исходнике": None, "9:16 (TikTok)": 9 / 16, "4:3": 4 / 3, "1:1": 1.0, "16:9": 16 / 9}
CELL_RATIO = 1.85  # высота ячейки символа к её ширине
VIDEO_FILTER = "Видео (*.mp4 *.mov *.mkv *.avi *.webm *.m4v *.wmv *.flv);;Все файлы (*)"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class ConvertError(Exception):
    pass


class Cancelled(Exception):
    pass


@dataclass(frozen=True)
class Settings:
    cols: int = 120            # символов в строке
    chars: str = CHARSETS[DEFAULT_CHARSET]
    brightness: float = 1.2
    contrast: float = 1.15
    color: tuple | None = None  # None = цвета исходного видео
    aspect: float | None = None
    short_side: int = 1080     # короткая сторона результата, px


@dataclass(frozen=True)
class VideoInfo:
    width: int
    height: int
    fps: Fraction
    duration: float


# ---------------------------------------------------------------- ffmpeg

def tool(name):
    path = shutil.which(name)
    if not path:
        raise ConvertError(f"Не найден {name}. Установите ffmpeg: winget install Gyan.FFmpeg")
    return path


def probe(path):
    result = subprocess.run(
        [tool("ffprobe"), "-v", "error", "-select_streams", "v:0", "-show_streams",
         "-show_format", "-of", "json", str(path)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=NO_WINDOW)
    streams = json.loads(result.stdout or "{}").get("streams") if result.returncode == 0 else None
    if not streams:
        raise ConvertError("Не удалось прочитать видео из этого файла.")
    data, s = json.loads(result.stdout), streams[0]

    def ratio(value):
        try:
            return Fraction(str(value).replace(":", "/"))
        except (ValueError, ZeroDivisionError):
            return Fraction(0)

    width, height = s["width"], s["height"]
    sar = ratio(s.get("sample_aspect_ratio"))
    if sar > 0:
        width = round(width * sar)
    # Видео с телефона часто хранится «на боку» с пометкой о повороте.
    rotation = next((d["rotation"] for d in s.get("side_data_list", []) if "rotation" in d), 0)
    if round(abs(float(rotation))) % 180 == 90:
        width, height = height, width
    fps = ratio(s.get("avg_frame_rate")) or ratio(s.get("r_frame_rate")) or Fraction(30)
    duration = float(s.get("duration") or data.get("format", {}).get("duration") or 0)
    return VideoInfo(width, height, min(fps, Fraction(60)), duration)


# ---------------------------------------------------------------- рендер

class Renderer:
    """Рисует кадры из символов. Создавать в главном потоке (использует шрифты Qt)."""

    def __init__(self, info, settings):
        self.info, self.s = info, settings
        src = info.width / info.height
        aspect = settings.aspect or src
        width = settings.short_side * max(aspect, 1.0)
        self.cell_w = max(3, round(width / settings.cols))
        self.cell_h = round(self.cell_w * CELL_RATIO)
        self.cols = settings.cols
        self.rows = max(1, round(self.cols * self.cell_w / aspect / self.cell_h))
        self.width, self.height = self.cols * self.cell_w, self.rows * self.cell_h

        self.vf = f"scale={self.cols}:{self.rows}:flags=area"
        if aspect < src:
            self.vf = f"crop=iw*{aspect / src:.6f}:ih," + self.vf
        elif aspect > src:
            self.vf = f"crop=iw:ih*{src / aspect:.6f}," + self.vf

        chars = settings.chars
        atlas = self._draw_glyphs(chars)
        if chars not in CHARSETS.values():
            # Свои символы сами раскладываем от «пустых» к «плотным».
            atlas = atlas[np.argsort(atlas.mean(axis=(1, 2)), kind="stable")]
        self.atlas = atlas

    def _draw_glyphs(self, chars):
        w, h = self.cell_w, self.cell_h
        font = QFont("Consolas")
        font.setStyleHint(QFont.StyleHint.Monospace)
        font.setPixelSize(100)
        font.setPixelSize(max(4, round(100 * w / QFontMetricsF(font).horizontalAdvance("M"))))
        font.setBold(True)
        metrics = QFontMetricsF(font)
        baseline = (h + metrics.capHeight()) / 2 - metrics.descent() * 0.15
        atlas = np.zeros((len(chars), h, w), np.uint8)
        for i, ch in enumerate(chars):
            if ch in " ░▒▓█":
                atlas[i] = " ░▒▓█".index(ch) * 255 // 4
                continue
            image = QImage(w, h, QImage.Format.Format_Grayscale8)
            image.fill(0)
            painter = QPainter(image)
            painter.setFont(font)
            painter.setPen(QColor("white"))
            painter.drawText(round((w - metrics.horizontalAdvance(ch)) / 2), round(baseline), ch)
            painter.end()
            raw = np.frombuffer(image.constBits(), np.uint8).reshape(h, image.bytesPerLine())
            atlas[i] = raw[:, :w]
        return atlas

    def render(self, small):
        """small: (rows, cols, 3) uint8 -> готовый кадр (height, width, 3) uint8."""
        rgb = (small.astype(np.float32) / 255 - 0.5) * self.s.contrast + 0.5
        rgb = np.clip(rgb * self.s.brightness, 0, 1)
        lum = rgb @ np.array([0.299, 0.587, 0.114], np.float32)
        index = np.minimum((lum * len(self.atlas)).astype(np.intp), len(self.atlas) - 1)
        if self.s.color:
            level = 0.35 + 0.65 * lum[..., None]
            rgb = level * (np.array(self.s.color, np.float32) / 255)
        color = (rgb * 255).astype(np.uint16)

        mask = self.atlas[index].transpose(0, 2, 1, 3).reshape(self.height, self.width)
        frame = np.empty((self.height, self.width, 3), np.uint8)
        for c in range(3):
            plane = color[..., c].repeat(self.cell_h, 0).repeat(self.cell_w, 1)
            frame[..., c] = (plane * mask) // 255
        return frame

    def preview(self, path, seconds):
        def grab(t):
            return subprocess.run(
                [tool("ffmpeg"), "-v", "error", "-ss", f"{t:.3f}", "-i", str(path), "-map", "0:v:0",
                 "-frames:v", "1", "-vf", self.vf, "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                stdin=subprocess.DEVNULL, capture_output=True, creationflags=NO_WINDOW).stdout

        size = self.rows * self.cols * 3
        data = grab(seconds)
        if len(data) < size:  # позиция оказалась за последним кадром
            data = grab(0)
        if len(data) < size:
            raise ConvertError("Не удалось получить кадр из видео.")
        return self.render(np.frombuffer(data[:size], np.uint8).reshape(self.rows, self.cols, 3))

    def convert(self, source, target, progress=lambda done, total: None, cancelled=lambda: False):
        source, target = Path(source), Path(target)
        if source.resolve() == target.resolve():
            raise ConvertError("Результат нельзя сохранять поверх исходного видео.")
        partial = target.with_name(target.stem + ".part.mp4")
        fps = f"{self.info.fps.numerator}/{self.info.fps.denominator}"
        total = max(1, round(self.info.duration * self.info.fps))
        size = self.rows * self.cols * 3
        ffmpeg = tool("ffmpeg")
        decoder = encoder = None
        with tempfile.TemporaryFile() as dec_log, tempfile.TemporaryFile() as enc_log:
            def fail(log):
                log.seek(0)
                text = log.read().decode("utf-8", "replace").strip()
                return ConvertError("Ошибка ffmpeg:\n" + text[-800:])

            try:
                decoder = subprocess.Popen(
                    [ffmpeg, "-v", "error", "-i", str(source), "-map", "0:v:0",
                     "-vf", f"fps={fps},{self.vf}", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=dec_log,
                    creationflags=NO_WINDOW)
                encoder = subprocess.Popen(
                    [ffmpeg, "-v", "error", "-y",
                     "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{self.width}x{self.height}",
                     "-r", fps, "-i", "-", "-i", str(source),
                     "-map", "0:v:0", "-map", "1:a:0?",
                     "-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2,scale=out_color_matrix=bt709:out_range=tv",
                     "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p",
                     "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
                     "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(partial)],
                    stdin=subprocess.PIPE, stderr=enc_log, creationflags=NO_WINDOW)
                done = 0
                while len(data := decoder.stdout.read(size)) == size:
                    if cancelled():
                        raise Cancelled
                    small = np.frombuffer(data, np.uint8).reshape(self.rows, self.cols, 3)
                    try:
                        encoder.stdin.write(self.render(small))
                    except OSError:
                        encoder.wait()
                        raise fail(enc_log) from None
                    done += 1
                    progress(min(done, total), total)
                if decoder.wait() != 0 or done == 0:
                    raise fail(dec_log)
                try:
                    encoder.stdin.close()
                except OSError:
                    pass
                if encoder.wait() != 0:
                    raise fail(enc_log)
                os.replace(partial, target)
            finally:
                for process in (decoder, encoder):
                    if process and process.poll() is None:
                        process.kill()
                        process.wait()
                partial.unlink(missing_ok=True)


# ---------------------------------------------------------------- окно

class PreviewThread(QThread):
    ready = Signal(object)
    failed = Signal(str)

    def __init__(self, renderer, path, seconds, parent):
        super().__init__(parent)
        self.args = renderer, path, seconds

    def run(self):
        renderer, path, seconds = self.args
        try:
            self.ready.emit(renderer.preview(path, seconds))
        except Exception as e:
            self.failed.emit(str(e))


class ConvertThread(QThread):
    progress = Signal(int, int)
    done = Signal(str)  # пусто = успех, иначе текст ошибки

    def __init__(self, renderer, source, target, parent):
        super().__init__(parent)
        self.renderer, self.source, self.target = renderer, source, target

    def run(self):
        try:
            self.renderer.convert(self.source, self.target, self.progress.emit,
                                  self.isInterruptionRequested)
            self.done.emit("")
        except Cancelled:
            self.done.emit("cancelled")
        except Exception as e:
            self.done.emit(str(e) or type(e).__name__)


class Window(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Видео из символов")
        self.resize(1080, 680)
        self.setAcceptDrops(True)
        self.path = self.info = self.pixmap = self.target = None
        self.color = (0, 255, 90)
        self.preview_thread = self.convert_thread = None
        self.preview_dirty = False

        self.view = QLabel("Перетащите видео сюда\nили нажмите «Открыть видео»")
        self.view.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.view.setMinimumSize(420, 320)
        self.view.setStyleSheet("background:#000; color:#999; font-size:18px;")
        self.position = self._slider(0, 1000, 300)
        self.position.setToolTip("Какой момент видео показать в предпросмотре")

        self.open_button = QPushButton("Открыть видео")
        self.open_button.clicked.connect(self.choose_file)
        self.file_label = QLabel("Файл не выбран")
        self.file_label.setWordWrap(True)

        self.cols = self._slider(40, 240, 120)
        self.cols_label = QLabel()
        self.brightness = self._slider(50, 300, 120)
        self.contrast = self._slider(50, 250, 115)
        self.charset = QComboBox()
        self.charset.setEditable(True)
        self.charset.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.charset.addItems(CHARSETS)
        self.charset.setToolTip("Выберите набор или впишите свои символы")
        self.charset.currentTextChanged.connect(self.schedule_preview)
        self.color_mode = QComboBox()
        self.color_mode.addItems(["Цвета видео", "Белый", "Свой цвет…"])
        self.color_mode.activated.connect(self.color_chosen)
        self.aspect = QComboBox()
        self.aspect.addItems(ASPECTS)
        self.aspect.currentTextChanged.connect(self.schedule_preview)
        self.quality = QComboBox()
        for side in (720, 1080, 1440):
            self.quality.addItem(f"{side}p", side)
        self.quality.setCurrentIndex(1)
        self.quality.currentIndexChanged.connect(self.schedule_preview)

        form = QFormLayout()
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapAllRows)
        form.addRow(self.cols_label, self.cols)
        form.addRow("Символы", self.charset)
        form.addRow("Цвет", self.color_mode)
        form.addRow("Яркость", self.brightness)
        form.addRow("Контраст", self.contrast)
        form.addRow("Формат кадра", self.aspect)
        form.addRow("Качество", self.quality)
        self.options = QWidget()
        self.options.setLayout(form)
        form.setContentsMargins(0, 0, 0, 0)

        self.convert_button = QPushButton("Создать видео")
        self.convert_button.setMinimumHeight(40)
        self.convert_button.setEnabled(False)
        self.convert_button.clicked.connect(self.convert_clicked)
        self.bar = QProgressBar()
        self.bar.hide()
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.play_button = QPushButton("Открыть результат")
        self.play_button.hide()
        self.play_button.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.target))))

        left = QVBoxLayout()
        left.addWidget(self.view, 1)
        left.addWidget(self.position)
        right = QVBoxLayout()
        for w in (self.open_button, self.file_label, self.options):
            right.addWidget(w)
        right.addStretch()
        for w in (self.status, self.bar, self.play_button, self.convert_button):
            right.addWidget(w)
        panel = QWidget()
        panel.setLayout(right)
        panel.setFixedWidth(280)
        root = QHBoxLayout()
        root.addLayout(left, 1)
        root.addWidget(panel)
        central = QWidget()
        central.setLayout(root)
        self.setCentralWidget(central)

        self.timer = QTimer(self, singleShot=True, interval=150)
        self.timer.timeout.connect(self.start_preview)
        self.schedule_preview()

    def _slider(self, low, high, value):
        slider = QSlider(Qt.Orientation.Horizontal)
        slider.setRange(low, high)
        slider.setValue(value)
        slider.valueChanged.connect(self.schedule_preview)
        return slider

    def settings(self):
        text = self.charset.currentText()
        chars = CHARSETS.get(text) or "".join(dict.fromkeys(" " + text))
        color = [None, (255, 255, 255), self.color][self.color_mode.currentIndex()]
        return Settings(self.cols.value(), chars, self.brightness.value() / 100,
                        self.contrast.value() / 100, color, ASPECTS[self.aspect.currentText()],
                        self.quality.currentData())

    # --- выбор файла
    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls() and not self.convert_thread:
            event.acceptProposedAction()

    def dropEvent(self, event):
        self.load(event.mimeData().urls()[0].toLocalFile())

    def choose_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "Выберите видео", "", VIDEO_FILTER)
        if path:
            self.load(path)

    def load(self, path):
        try:
            info = probe(path)
        except ConvertError as e:
            QMessageBox.warning(self, "Не получилось открыть", str(e))
            return
        self.path, self.info = Path(path), info
        self.file_label.setText(f"{self.path.name}\n{info.width}×{info.height}, {info.duration:.1f} с")
        self.convert_button.setEnabled(True)
        self.play_button.hide()
        self.status.clear()
        self.schedule_preview()

    def color_chosen(self, index):
        if index == 2:
            picked = QColorDialog.getColor(QColor(*self.color), self, "Цвет символов")
            if picked.isValid():
                self.color = picked.getRgb()[:3]
        self.schedule_preview()

    # --- предпросмотр
    def schedule_preview(self, *_):
        if hasattr(self, "timer"):
            self.cols_label.setText(f"Символов в строке: {self.cols.value()}")
            self.timer.start()

    def start_preview(self):
        if not self.path or self.convert_thread:
            return
        if self.preview_thread:
            self.preview_dirty = True
            return
        seconds = self.info.duration * self.position.value() / 1000
        thread = PreviewThread(Renderer(self.info, self.settings()), self.path, seconds, self)
        thread.ready.connect(self.show_frame)
        thread.failed.connect(self.status.setText)
        thread.finished.connect(self.preview_finished)
        self.preview_thread = thread
        thread.start()

    def preview_finished(self):
        self.preview_thread.deleteLater()
        self.preview_thread = None
        if self.preview_dirty:
            self.preview_dirty = False
            self.start_preview()

    def show_frame(self, frame):
        h, w, _ = frame.shape
        self.pixmap = QPixmap.fromImage(QImage(frame.data, w, h, w * 3, QImage.Format.Format_RGB888))
        self.fit_pixmap()

    def fit_pixmap(self):
        if self.pixmap:
            self.view.setPixmap(self.pixmap.scaled(
                self.view.size(), Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit_pixmap()

    # --- конвертация
    def convert_clicked(self):
        if self.convert_thread:
            self.convert_thread.requestInterruption()
            self.convert_button.setEnabled(False)
            return
        suggested = self.path.with_name(self.path.stem + "_ascii.mp4")
        target, _ = QFileDialog.getSaveFileName(self, "Куда сохранить", str(suggested), "MP4 (*.mp4)")
        if target:
            self.start_convert(target)

    def start_convert(self, target):
        self.target = Path(target)
        thread = ConvertThread(Renderer(self.info, self.settings()), self.path, self.target, self)
        thread.progress.connect(self.show_progress)
        thread.done.connect(self.convert_done)
        self.convert_thread = thread
        self.set_busy(True)
        thread.start()

    def show_progress(self, done, total):
        self.bar.setMaximum(total)
        self.bar.setValue(done)

    def set_busy(self, busy):
        for w in (self.options, self.open_button, self.position):
            w.setEnabled(not busy)
        self.bar.setValue(0)
        self.bar.setVisible(busy)
        self.play_button.hide()
        self.status.setText("Создаю видео…" if busy else "")
        self.convert_button.setText("Отмена" if busy else "Создать видео")
        self.convert_button.setEnabled(True)

    def convert_done(self, error):
        self.convert_thread.wait()
        self.convert_thread.deleteLater()
        self.convert_thread = None
        self.set_busy(False)
        if not error:
            self.status.setText(f"Готово: {self.target.name}")
            self.play_button.show()
        elif error == "cancelled":
            self.status.setText("Отменено")
        else:
            QMessageBox.critical(self, "Ошибка", error)

    def closeEvent(self, event):
        if self.convert_thread:
            self.convert_thread.requestInterruption()
            self.convert_thread.wait()
        if self.preview_thread:
            self.preview_thread.wait()
        super().closeEvent(event)


# ---------------------------------------------------------------- запуск

def main():
    app = QApplication(sys.argv[:1])
    if len(sys.argv) == 1:
        window = Window()
        window.show()
        return app.exec()

    d = Settings()
    parser = argparse.ArgumentParser(description="Видео -> видео из символов")
    parser.add_argument("input")
    parser.add_argument("-o", "--output")
    parser.add_argument("--cols", type=int, default=d.cols, help="символов в строке")
    parser.add_argument("--chars", default=d.chars, help="свои символы")
    parser.add_argument("--brightness", type=float, default=d.brightness)
    parser.add_argument("--contrast", type=float, default=d.contrast)
    parser.add_argument("--color", help="один цвет для всех символов, например #00ff5a")
    parser.add_argument("--aspect", choices=["9:16", "4:3", "1:1", "16:9"])
    parser.add_argument("--quality", type=int, default=d.short_side, help="короткая сторона, px")
    a = parser.parse_args()
    if a.cols < 1 or not a.chars:
        parser.error("нужны хотя бы один столбец и один символ")
    if a.color and not QColor(a.color).isValid():
        parser.error("непонятный цвет: " + a.color)
    color = QColor(a.color).getRgb()[:3] if a.color else None
    aspect = float(Fraction(a.aspect.replace(":", "/"))) if a.aspect else None
    output = a.output or Path(a.input).with_name(Path(a.input).stem + "_ascii.mp4")
    settings = Settings(a.cols, a.chars, a.brightness, a.contrast, color, aspect, a.quality)

    def progress(done, total):
        if done % 30 == 0 or done == total:
            print(f"\r{done}/{total}", end="", flush=True)

    try:
        Renderer(probe(a.input), settings).convert(a.input, output, progress)
    except ConvertError as e:
        print(e, file=sys.stderr)
        return 1
    print(f"\nГотово: {output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
