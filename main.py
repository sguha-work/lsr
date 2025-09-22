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
	Detect available microphones and speakers.
	Returns (mic_list, speaker_list).
	"""
	system = platform.system()
	mic_list = []
	speaker_list = []

	# 1) Try sounddevice (cross-platform, uses PortAudio)
	try:
		import sounddevice as sd
		devs = sd.query_devices()
		for i, d in enumerate(devs):
			if d['max_input_channels'] > 0:
				mic_list.append(d['name'])
			if d['max_output_channels'] > 0:
				speaker_list.append(d['name'])
		# fallback to default if none found
		if not mic_list:
			mic_list = ["Unknown Microphone"]
		if not speaker_list:
			speaker_list = ["Unknown Speaker"]
		return mic_list, speaker_list
	except Exception:
		pass

	# 2) Linux: use pactl
	if system == "Linux":
		try:
			out = subprocess.check_output(["pactl", "list", "sources"], stderr=subprocess.DEVNULL, text=True)
			mic_list = re.findall(r'Name: (.+)', out)
			if not mic_list:
				mic_list = ["Unknown Microphone"]
			out2 = subprocess.check_output(["pactl", "list", "sinks"], stderr=subprocess.DEVNULL, text=True)
			speaker_list = re.findall(r'Name: (.+)', out2)
			if not speaker_list:
				speaker_list = ["Unknown Speaker"]
			return mic_list, speaker_list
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
					if line.strip() == "" or "DirectShow video devices" in line:
						break
					m = re.search(r'"(.+)"', line)
					if m:
						audio_devices.append(m.group(1))
			if audio_devices:
				mic_list = audio_devices
				# prefer virtual-audio-capturer for speaker
				speaker_list = [d for d in audio_devices if "virtual-audio-capturer" in d.lower()]
				if not speaker_list:
					speaker_list = audio_devices
			else:
				mic_list = ["Unknown Microphone"]
				speaker_list = ["Unknown Speaker"]
			return mic_list, speaker_list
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
					m = re.search(r'\]\s*\[(\d+)\]\s*(.+)$', line)
					if not m:
						m = re.search(r'\]\s*(.+)$', line)
					if m:
						name = m.group(2).strip() if len(m.groups()) >= 2 else m.group(1).strip()
						audio_devices.append(name)
			if audio_devices:
				mic_list = audio_devices
				speaker_list = audio_devices  # macOS doesn't list output separately
			else:
				mic_list = ["Unknown Microphone"]
				speaker_list = ["Unknown Speaker"]
			return mic_list, speaker_list
		except Exception:
			pass

	# Last resort
	return ["Unknown Microphone"], ["Unknown Speaker"]

def choose_device(devices, device_type):
	"""
	Prompt user to choose a device from the list.
	Returns selected device name.
	"""
	if len(devices) == 1:
		return devices[0]
	print(f"\nMultiple {device_type}s detected. Choose one:")
	for idx, name in enumerate(devices, 1):
		print(f"  {idx}: {name}")
	while True:
		try:
			choice = input(f"Select {device_type} [1-{len(devices)}]: ")
			num = int(choice)
			if 1 <= num <= len(devices):
				return devices[num - 1]
		except Exception:
			pass
		print("Invalid selection. Try again.")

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

	# Fetch available microphones and speakers
	mic_list, speaker_list = get_audio_devices()

	# Choose microphone and speaker if multiple
	mic_name = choose_device(mic_list, "Microphone")
	speaker_name = choose_device(speaker_list, "Speaker")

	# Display chosen microphone and speaker as a table
	table = PrettyTable()
	table.field_names = ["Device Type", "Device Name"]
	table.add_row(["Selected Microphone", mic_name])
	table.add_row(["-----------------", "-----------------"])  # Divider row
	table.add_row(["Selected Speaker", speaker_name])
	print(table)

	if system == "Windows":
		# Use virtual-audio-capturer for speaker if available
		if "virtual-audio-capturer" not in speaker_name.lower():
			print("Warning: For speaker/system audio recording, 'virtual-audio-capturer' is recommended. See https://github.com/rdp/screen-capture-recorder-to-video-windows-free")
		command = [
			ffmpeg_exe,
			"-y",
			"-f", "gdigrab",
			"-framerate", "30",
			"-i", "desktop",
			"-f", "dshow", "-i", f"audio={mic_name}",
			"-f", "dshow", "-i", f"audio={speaker_name}",
			"-filter_complex", "[1:a][2:a]amix=inputs=2:duration=longest[a]",
			"-map", "0:v", "-map", "[a]",
			"-t", str(duration),
			output_file
		]
	elif system == "Linux":
		# PulseAudio: prompt for monitor source for speaker
		if not speaker_name.endswith(".monitor"):
			print("Tip: For system audio, select a PulseAudio monitor source (usually ends with '.monitor').")
		command = [
			ffmpeg_exe,
			"-y",
			"-f", "x11grab",
			"-framerate", "30",
			"-i", ":0.0",
			"-f", "pulse", "-i", mic_name,
			"-f", "pulse", "-i", speaker_name,
			"-filter_complex", "[1:a][2:a]amix=inputs=2:duration=longest[a]",
			"-map", "0:v", "-map", "[a]",
			"-t", str(duration),
			output_file
		]
	elif system == "Darwin":  # macOS
		# AVFoundation cannot record system audio natively
		print("Note: macOS cannot record system audio without third-party tools (e.g. BlackHole, Soundflower, Loopback). Only microphone will be recorded.")
		command = [
			ffmpeg_exe,
			"-y",
			"-f", "avfoundation",
			"-framerate", "30",
			"-i", "1:0",  # 1: screen, 0: default audio input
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
	record_screen_audio(output_file="screen_audio_recording.mp4", duration=2000)
