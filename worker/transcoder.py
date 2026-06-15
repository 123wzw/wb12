import os
import re
import subprocess
import time
import signal
import threading
from typing import Optional, Callable, Dict, Any
from dataclasses import dataclass

import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from shared.config import settings
from shared.models import RESOLUTION_MAP, ResolutionProfile


@dataclass
class FrameProgress:
    progress: float
    current_frame: int
    total_frames: int
    fps: float


@dataclass
class TranscodeResult:
    success: bool
    output_size: Optional[int] = None
    error_message: Optional[str] = None


class VideoTranscoder:
    DURATION_PATTERN = re.compile(r"Duration: (\d+):(\d+):(\d+\.\d+)")
    TIME_PATTERN = re.compile(r"time=(\d+):(\d+):(\d+\.\d+)")
    OUT_TIME_MS_PATTERN = re.compile(r"out_time_ms=(\d+)")
    FRAME_PATTERN = re.compile(r"frame=(\d+)")
    FPS_PATTERN = re.compile(r"fps=([\d.]+)")
    TOTAL_FRAMES_PATTERN = re.compile(r"nb_frames=(\d+)")

    def __init__(self, ffmpeg_path: str = None, chunk_size: int = None):
        self.ffmpeg_path = ffmpeg_path or settings.FFMPEG_PATH
        self.chunk_size = chunk_size or settings.CHUNK_SIZE
        self._process: Optional[subprocess.Popen] = None
        self._is_paused = False
        self._is_cancelled = False
        self._stdin_thread: Optional[threading.Thread] = None
        self._stdout_thread: Optional[threading.Thread] = None
        self._stderr_thread: Optional[threading.Thread] = None
        self._error_buffer = []
        self._output_size = 0

    def probe_duration(self, input_path: str) -> Optional[float]:
        try:
            result = subprocess.run(
                [self.ffmpeg_path, "-i", input_path, "-hide_banner"],
                capture_output=True,
                text=True,
                timeout=30
            )
            output = result.stderr
            match = self.DURATION_PATTERN.search(output)
            if match:
                hours, minutes, seconds = match.groups()
                return int(hours) * 3600 + int(minutes) * 60 + float(seconds)
        except Exception:
            pass
        return None

    def probe_total_frames(self, input_path: str) -> Optional[int]:
        try:
            result = subprocess.run(
                [self.ffmpeg_path, "-i", input_path, "-f", "null", "-hide_banner", "-"],
                capture_output=True,
                text=True,
                timeout=60
            )
            match = self.FRAME_PATTERN.search(result.stderr)
            if match:
                return int(match.group(1))
        except Exception:
            pass
        return None

    def _get_codec_args(self, codec: str) -> list:
        codec_map = {
            "h264": ["-c:v", "libx264", "-preset", "medium", "-crf", "23"],
            "h265": ["-c:v", "libx265", "-preset", "medium", "-crf", "28"]
        }
        return codec_map.get(codec, codec_map["h264"])

    def _get_resolution_args(self, resolution: str) -> list:
        try:
            profile = ResolutionProfile(resolution)
        except ValueError:
            return []

        res_info = RESOLUTION_MAP.get(profile)
        if res_info is None:
            return []

        return [
            "-vf", f"scale={res_info['width']}:{res_info['height']}:force_original_aspect_ratio=decrease,pad={res_info['width']}:{res_info['height']}:(ow-iw)/2:(oh-ih)/2",
            "-maxrate", res_info["bitrate"],
            "-bufsize", str(int(res_info["bitrate"].rstrip("k")) * 2) + "k"
        ]

    def _feed_stdin(self, input_path: str):
        try:
            with open(input_path, "rb") as f:
                while True:
                    if self._is_cancelled:
                        break
                    if self._is_paused:
                        time.sleep(0.1)
                        continue
                    chunk = f.read(self.chunk_size)
                    if not chunk:
                        break
                    try:
                        self._process.stdin.write(chunk)
                        self._process.stdin.flush()
                    except (BrokenPipeError, OSError):
                        break
        except Exception as e:
            self._error_buffer.append(f"stdin error: {e}")
        finally:
            try:
                self._process.stdin.close()
            except:
                pass

    def _read_stdout(self, output_path: str):
        bytes_written = 0
        try:
            with open(output_path, "wb") as f:
                while True:
                    if self._is_cancelled:
                        break
                    try:
                        chunk = self._process.stdout.read(self.chunk_size)
                    except (BrokenPipeError, OSError):
                        break
                    if not chunk:
                        break
                    f.write(chunk)
                    bytes_written += len(chunk)
        except Exception as e:
            self._error_buffer.append(f"stdout error: {e}")
        return bytes_written

    def _read_stderr(
        self,
        duration: Optional[float],
        total_frames: Optional[int],
        progress_callback: Optional[Callable[[FrameProgress], None]]
    ):
        last_progress = 0.0
        buffer = ""
        try:
            while True:
                if self._is_cancelled:
                    break
                try:
                    char = self._process.stderr.read(1)
                except (BrokenPipeError, OSError):
                    break
                if not char:
                    break
                if char == "\n" or char == "\r":
                    line = buffer.strip()
                    buffer = ""
                    if line:
                        self._error_buffer.append(line)
                        if progress_callback and (duration and duration > 0 or total_frames):
                            self._parse_progress_line(line, duration, total_frames, progress_callback, last_progress)
                            out_match = self.OUT_TIME_MS_PATTERN.search(line)
                            if out_match:
                                try:
                                    ms = int(out_match.group(1))
                                    current_sec = ms / 1_000_000.0
                                    progress = min(current_sec / duration * 100, 99.9) if duration else 0.0
                                    last_progress = progress
                                except (ValueError, IndexError):
                                    pass
                else:
                    buffer += char
        except Exception as e:
            self._error_buffer.append(f"stderr error: {e}")

    def _parse_progress_line(
        self,
        line: str,
        duration: Optional[float],
        total_frames: Optional[int],
        progress_callback: Callable[[FrameProgress], None],
        last_progress: float
    ):
        current_frame = None
        fps = None
        current_sec = None

        frame_match = self.FRAME_PATTERN.search(line)
        if frame_match:
            try:
                current_frame = int(frame_match.group(1))
            except ValueError:
                pass

        fps_match = self.FPS_PATTERN.search(line)
        if fps_match:
            try:
                fps = float(fps_match.group(1))
            except ValueError:
                pass

        out_match = self.OUT_TIME_MS_PATTERN.search(line)
        if out_match:
            try:
                ms = int(out_match.group(1))
                current_sec = ms / 1_000_000.0
            except (ValueError, IndexError):
                pass
        else:
            time_match = self.TIME_PATTERN.search(line)
            if time_match:
                try:
                    hours, minutes, seconds = time_match.groups()
                    current_sec = int(hours) * 3600 + int(minutes) * 60 + float(seconds)
                except (ValueError, IndexError):
                    pass

        if current_sec is not None and duration and duration > 0:
            progress = min(current_sec / duration * 100, 99.9)
            if progress - last_progress >= 0.01:
                progress_callback(FrameProgress(
                    progress=progress,
                    current_frame=current_frame or 0,
                    total_frames=total_frames or 0,
                    fps=fps or 0.0
                ))

        elif current_frame is not None and total_frames and total_frames > 0:
            progress = min(current_frame / total_frames * 100, 99.9)
            if progress - last_progress >= 0.01:
                progress_callback(FrameProgress(
                    progress=progress,
                    current_frame=current_frame,
                    total_frames=total_frames,
                    fps=fps or 0.0
                ))

    def _check_control(self, control_check: Optional[Callable[[], Optional[str]]]):
        while self._process and self._process.poll() is None:
            if self._is_cancelled:
                break
            if control_check:
                action = control_check()
                if action == "cancel":
                    self._is_cancelled = True
                    try:
                        self._process.terminate()
                    except:
                        pass
                    break
                elif action == "pause" and not self._is_paused:
                    self._is_paused = True
                    try:
                        self._process.send_signal(signal.SIGSTOP)
                    except:
                        pass
                elif action == "resume" and self._is_paused:
                    self._is_paused = False
                    try:
                        self._process.send_signal(signal.SIGCONT)
                    except:
                        pass
            time.sleep(0.2)

    def transcode(
        self,
        input_path: str,
        output_path: str,
        codec: str,
        resolution: str = "original",
        duration: Optional[float] = None,
        total_frames: Optional[int] = None,
        progress_callback: Optional[Callable[[FrameProgress], None]] = None,
        control_check: Optional[Callable[[], Optional[str]]] = None
    ) -> TranscodeResult:
        if not os.path.exists(input_path):
            return TranscodeResult(success=False, error_message="Input file not found")

        if duration is None:
            duration = self.probe_duration(input_path)

        codec_args = self._get_codec_args(codec)
        resolution_args = self._get_resolution_args(resolution)
        output_dir = os.path.dirname(output_path)
        if output_dir:
            os.makedirs(output_dir, exist_ok=True)

        self._is_cancelled = False
        self._is_paused = False
        self._error_buffer = []
        self._output_size = 0

        cmd = [
            self.ffmpeg_path,
            "-i", "pipe:0",
            *resolution_args,
            *codec_args,
            "-c:a", "aac",
            "-b:a", "128k",
            "-f", "mp4",
            "-movflags", "frag_keyframe+empty_moov",
            "-progress", "pipe:2",
            "-nostats",
            "-y",
            "pipe:1"
        ]

        try:
            self._process = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                bufsize=0
            )

            self._stdin_thread = threading.Thread(target=self._feed_stdin, args=(input_path,), daemon=True)
            self._stdout_thread = threading.Thread(target=self._read_stdout_to_attr, args=(output_path,), daemon=True)
            self._stderr_thread = threading.Thread(target=self._read_stderr, args=(duration, total_frames, progress_callback), daemon=True)
            control_thread = threading.Thread(target=self._check_control, args=(control_check,), daemon=True)

            self._stdin_thread.start()
            self._stdout_thread.start()
            self._stderr_thread.start()
            control_thread.start()

            self._stdin_thread.join()
            self._stdout_thread.join()
            self._stderr_thread.join()
            control_thread.join(timeout=2)

            return_code = self._process.wait(timeout=10)
            output_size = self._output_size

            if self._is_cancelled:
                if os.path.exists(output_path):
                    try:
                        os.remove(output_path)
                    except:
                        pass
                return TranscodeResult(success=False, error_message="Transcoding cancelled")

            if return_code == 0 and output_size > 0:
                if progress_callback:
                    progress_callback(FrameProgress(progress=100.0, current_frame=total_frames or 0, total_frames=total_frames or 0, fps=0.0))
                actual_size = os.path.getsize(output_path) if os.path.exists(output_path) else output_size
                return TranscodeResult(success=True, output_size=actual_size)
            else:
                error_msg = "\n".join(self._error_buffer[-20:]) if self._error_buffer else f"FFmpeg failed with code {return_code}"
                if os.path.exists(output_path):
                    try:
                        os.remove(output_path)
                    except:
                        pass
                return TranscodeResult(success=False, error_message=error_msg[:1000])

        except Exception as e:
            if self._process:
                try:
                    self._process.terminate()
                except:
                    pass
            return TranscodeResult(success=False, error_message=str(e))
        finally:
            self._process = None
            self._stdin_thread = None
            self._stdout_thread = None
            self._stderr_thread = None

    def _read_stdout_to_attr(self, output_path: str):
        self._output_size = self._read_stdout(output_path)

    def stop(self):
        self._is_cancelled = True
        if self._process:
            try:
                self._process.terminate()
            except:
                pass
