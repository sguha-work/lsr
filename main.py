import subprocess
import platform
import datetime
import os
import re
import shutil
import threading
import sys
from prettytable import PrettyTable  # Add this import for table display

def find_ffmpeg():
	"""
	Return path to ffmpeg executable or raise FileNotFoundError with instructions.
	Checks:
	 - PATH via shutil.which
	 - imageio_ffmpeg.get_ffmpeg_exe() if imageio-ffmpeg is installed
	 - a few common installation paths
	"""
	# 1) PATH
	ff = shutil.which("ffmpeg")
	if ff:
		return ff

	# 2) imageio-ffmpeg
	try:
		import imageio_ffmpeg as iioff
		ff = iioff.get_ffmpeg_exe()
		if ff and os.path.exists(ff):
			return ff
	except Exception:
		pass

	# 3) Common paths
	common_paths = []
	if platform.system() == "Windows":
		common_paths += [
			r"C:\Program Files\ffmpeg\bin\ffmpeg.exe",
			r"C:\Program Files (x86)\ffmpeg\bin\ffmpeg.exe"
		]
	else:
		common_paths += [
			"/usr/local/bin/ffmpeg",
			"/opt/homebrew/bin/ffmpeg",  # M1 Homebrew
			"/usr/bin/ffmpeg"
		]
	for p in common_paths:
		if os.path.exists(p):
			return p

	# Not found -> raise with actionable guidance
	raise FileNotFoundError(
		"ffmpeg executable not found. Please install ffmpeg and ensure it is on your PATH.\n"
		"Linux: apt/snap/dnf e.g. `sudo apt install ffmpeg` or `sudo dnf install ffmpeg`.\n"
		"macOS: `brew install ffmpeg` (Homebrew) or install from https://ffmpeg.org\n"
		"Windows: download from https://ffmpeg.org or install via choco: `choco install ffmpeg`.\n"
		"Alternatively you can `pip install imageio-ffmpeg` to provide a bundled ffmpeg binary to Python."
	)

def get_audio_devices():
	"""
	Try to determine active microphone and speaker names.
	1) Prefer using sounddevice (PortAudio) if available.
	2) Fallbacks:
	   - Linux: use `pactl info` to read Default Source/Sink.
	   - Windows: parse ffmpeg dshow device list (stderr).
	   - macOS: parse ffmpeg avfoundation device list (stderr).
	Returns (mic_name, speaker_name).
	"""
	system = platform.system()

	# 1) Try sounddevice (cross-platform, uses PortAudio)
	try:
		import sounddevice as sd
		devs = sd.query_devices()
		default = sd.default.device  # may be int or (in, out)
		if default is None:
			raise RuntimeError("sounddevice has no default device")
		if isinstance(default, (tuple, list)):
			in_id, out_id = default
		else:
			in_id = default
			out_id = default
		mic = devs[in_id]['name'] if in_id is not None and 0 <= in_id < len(devs) else "Unknown Microphone"
		speaker = devs[out_id]['name'] if out_id is not None and 0 <= out_id < len(devs) else "Unknown Speaker"
		return mic, speaker
	except Exception:
		# Fall through to OS-specific methods
		pass

	# 2) Linux: use pactl
	if system == "Linux":
		try:
			out = subprocess.check_output(["pactl", "info"], stderr=subprocess.DEVNULL, text=True)
			src = re.search(r"Default Source:\s*(.+)", out)
			sink = re.search(r"Default Sink:\s*(.+)", out)
			mic = src.group(1).strip() if src else "Unknown Microphone"
			speaker = sink.group(1).strip() if sink else "Unknown Speaker"
			return mic, speaker
		except Exception:
			pass

	# 3) Windows: parse ffmpeg dshow device list
	if system == "Windows":
		try:
			ffmpeg_exe = find_ffmpeg()
			proc = subprocess.run(
				[ffmpeg_exe, "-list_devices", "true", "-f", "dshow", "-i", "dummy"],
				capture_output=True, text=True
			)
			stderr = proc.stderr or ""
			audio_devices = []
			collect = False
			for line in stderr.splitlines():
				if "DirectShow audio devices" in line:
					collect = True
					continue
				if collect:
					# empty line or next section breaks
					if line.strip() == "" or "DirectShow video devices" in line:
						break
					m = re.search(r'"(.+)"', line)
					if m:
						audio_devices.append(m.group(1))
			mic = audio_devices[0] if audio_devices else "Unknown Microphone"
			# prefer virtual-audio-capturer if present as speaker
			speaker = next((d for d in audio_devices if "virtual-audio-capturer" in d.lower()), (audio_devices[0] if audio_devices else "Unknown Speaker"))
			return mic, speaker
		except Exception:
			pass

	# 4) macOS: parse ffmpeg avfoundation device list
	if system == "Darwin":
		try:
			ffmpeg_exe = find_ffmpeg()
			proc = subprocess.run(
				[ffmpeg_exe, "-f", "avfoundation", "-list_devices", "true", "-i", "dummy"],
				capture_output=True, text=True
			)
			stderr = proc.stderr or ""
			audio_devices = []
			collect = False
			for line in stderr.splitlines():
				if "AVFoundation audio devices" in line:
					collect = True
					continue
				if collect:
					if line.strip() == "":
						break
					# lines look like: [AVFoundation input device @ 0x7fa...] [0] Built-in Microphone
					m = re.search(r'\]\s*\[(\d+)\]\s*(.+)$', line)
					if not m:
						# fallback simpler parse
						m = re.search(r'\]\s*(.+)$', line)
					if m:
						name = m.group(2).strip() if len(m.groups()) >= 2 else m.group(1).strip()
						audio_devices.append(name)
			mic = audio_devices[0] if audio_devices else "Unknown Microphone"
			# macOS doesn't list an "output" in avfoundation audio devices; reuse mic as best-effort
			speaker = mic
			return mic, speaker
		except Exception:
			pass

	# Last resort
	return "Unknown Microphone", "Unknown Speaker"

def getch():
	# Cross-platform single-character read (returns a string)
	if os.name == "nt":
		import msvcrt
		ch = msvcrt.getch()
		try:
			return ch.decode()
		except Exception:
			return ""
	else:
		import tty, termios
		fd = sys.stdin.fileno()
		old = termios.tcgetattr(fd)
		try:
			tty.setraw(fd)
			ch = sys.stdin.read(1)
			return ch
		finally:
			termios.tcsetattr(fd, termios.TCSADRAIN, old)

def _listen_for_stop(proc):
	"""
	Thread target: wait for uppercase 'C' (Shift+C) and send 'q' to ffmpeg stdin.
	"""
	print("Press Shift+C (uppercase 'C') to stop recording early.")
	try:
		while proc.poll() is None:
			ch = getch()
			if not ch:
				continue
			# Shift+C yields 'C' (capital C)
			if ch == "C":
				print("Stop command received; stopping recording...")
				try:
					# send 'q' to ffmpeg to terminate gracefully
					if proc.stdin:
						proc.stdin.write(b"q")
						proc.stdin.flush()
				except Exception:
					# fallback: terminate process
					try:
						proc.terminate()
					except Exception:
						pass
				break
	except Exception:
		# ensure we don't crash the main program if listener fails
		pass

def record_screen_audio(output_file="recording.mp4", duration=30):
	system = platform.system()
	
	# Timestamped output with start date and time
	start_time = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
	output_file = f"{os.path.splitext(output_file)[0]}_{start_time}.mp4"

	# Resolve ffmpeg executable up-front
	try:
		ffmpeg_exe = find_ffmpeg()
	except FileNotFoundError as e:
		# friendly message and exit early
		print(str(e))
		return

	# Fetch active microphone and speaker names
	mic_name, speaker_name = get_audio_devices()

	# Display active microphone and speaker names as a table
	table = PrettyTable()
	table.field_names = ["Device Type", "Device Name"]
	table.add_row(["Microphone", mic_name])
	table.add_row(["Speaker", speaker_name])
	print(table)

	if system == "Windows":
		# Screen + Microphone + Speaker (Windows WASAPI for system sound)
		command = [
			ffmpeg_exe,
			"-y",
			"-f", "gdigrab", "-i", "desktop",          # Screen capture
			"-f", "dshow", "-i", "audio=Microphone",   # Replace with your mic device name if needed
			"-f", "dshow", "-i", "audio=virtual-audio-capturer",  # Speaker capture (requires virtual audio device)
			"-filter_complex", "[1:a][2:a]amix=inputs=2:duration=longest[a]",
			"-map", "0:v", "-map", "[a]",
			"-t", str(duration),                       # Recording duration
			output_file
		]

	elif system == "Linux":
		# Linux: Screen + PulseAudio
		command = [
			ffmpeg_exe,
			"-y",
			"-f", "x11grab", "-i", ":0.0",             # Screen
			"-f", "pulse", "-i", "default",            # Default mic+speaker (can split if needed)
			"-t", str(duration),
			output_file
		]

	elif system == "Darwin":  # macOS
		# macOS: AVFoundation (requires extra setup for speaker capture)
		command = [
			ffmpeg_exe,
			"-y",
			"-f", "avfoundation", "-i", "1:0",         # Screen + mic device index
			"-t", str(duration),
			output_file
		]
	else:
		raise OSError("Unsupported OS")

	print("Running command:", " ".join(command))

	# Start ffmpeg as a subprocess we can control
	try:
		proc = subprocess.Popen(
			command,
			stdin=subprocess.PIPE,
			stdout=subprocess.PIPE,
			stderr=subprocess.STDOUT
		)
	except Exception as e:
		print("Failed to start ffmpeg:", e)
		return

	# Start listener thread to watch for Shift+C (uppercase 'C')
	listener = threading.Thread(target=_listen_for_stop, args=(proc,), daemon=True)
	listener.start()

	# Stream ffmpeg output to console while running
	try:
		for line in proc.stdout:
			try:
				sys.stdout.buffer.write(line)
			except Exception:
				# fallback to text write
				try:
					sys.stdout.write(line.decode(errors="ignore"))
				except Exception:
					pass
	finally:
		# Wait for ffmpeg to exit and join listener
		proc.wait()
		listener.join(timeout=1)
		print(f"Recording finished. Saved to: {output_file}")

if __name__ == "__main__":
	record_screen_audio(output_file="screen_audio_recording.mp4", duration=200)
