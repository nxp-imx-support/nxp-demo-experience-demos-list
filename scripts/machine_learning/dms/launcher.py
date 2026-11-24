#!/usr/bin/env python3

"""
Copyright 2024-2026 NXP
SPDX-License-Identifier: BSD-3-Clause

This script launches the i.MX DMS demo using a GUI
"""

import os
import sys
import json
import subprocess
import threading
import time
import gi

# Check for correct Gtk version
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk as gtk
from gi.repository import GLib

# Import utils
sys.path.append("/opt/gopoint-apps/scripts")
import utils

cur_path = os.path.dirname(os.path.abspath(__file__))

LIBCAMERA_MATCH_LIST = "nxp/neo,imx8-isi,uvcvideo"
""" Pipeline handlers libcamera is allowed to use.

NOTE the USB handler is named "uvcvideo", not "uvc". libcamera matches
factory names exactly, so writing "uvc" silently excludes USB cameras. """


def threaded(fn):
    """
    Handle threads out of main GTK thread
    """

    def wrapper(*args, **kwargs):
        threading.Thread(target=fn, args=args, kwargs=kwargs).start()

    return wrapper


def get_pipewire_cameras():
    """Return [(node_name, device_tree_path, description), ...] for usable
    libcamera camera nodes exposed by PipeWire.

    PipeWire holds the single libcamera CameraManager, which is what allows
    DMS and OMS to run as separate processes on the same camera: libcamera
    permits one CameraManager per process, and the nxp/neo pipeline handler
    takes exclusive ownership of the ISP.

    A node can exist yet advertise an EMPTY format list, in which case
    pipewiresrc cannot stream from it and fails with the misleading error
    "target not found". That happens when wireplumber cannot load the
    platform's libcamera IPA. Nodes are therefore filtered on their format
    count, not just on being present.

    node.name is derived from the device tree, so it is stable across
    reboots. The numeric node id and object.serial are NOT.
    """
    cameras = []

    env = os.environ.copy()
    env.setdefault("XDG_RUNTIME_DIR", "/run/user/0")

    try:
        result = subprocess.run(
            ["pw-dump"], capture_output=True, text=True,
            timeout=5, env=env)

        if result.returncode != 0:
            print("No PipeWire cameras: pw-dump failed", flush=True)
            return cameras

        for obj in json.loads(result.stdout):
            info = obj.get("info") or {}
            props = info.get("props") or {}

            if props.get("media.class") != "Video/Source":
                continue
            if props.get("device.api") != "libcamera":
                continue

            name = props.get("node.name")
            if not name:
                continue

            formats = (info.get("params") or {}).get("EnumFormat") or []

            if not formats:
                print(f"Skipping PipeWire node {name}: no formats. Check "
                      "that wireplumber can load the libcamera IPA.",
                      flush=True)
                continue

            cameras.append((
                name,
                props.get("api.libcamera.path", ""),
                props.get("node.description", "camera"),
            ))

    except (subprocess.SubprocessError, OSError, ValueError) as error:
        print(f"PipeWire camera enumeration failed: {error}", flush=True)

    return sorted(cameras)


def get_libcamera_cameras():
    """Return libcamera cameras that are NOT handled by UVC.

    UVC cameras already appear through utils.get_video_devices() as
    /dev/videoX, so listing them here as well would duplicate them.
    """
    cameras = []

    env = os.environ.copy()
    env["LIBCAMERA_PIPELINES_MATCH_LIST"] = LIBCAMERA_MATCH_LIST

    try:
        import re

        result = subprocess.run(
            ["cam", "-l"], capture_output=True, text=True,
            timeout=8, env=env)

        output = result.stdout + "\n" + result.stderr
        output = re.sub(
            r"\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])", "", output)

        handlers = dict(re.findall(
            r"Adding camera\s+'([^']+)'\s+for pipeline handler\s+([^\s\r\n]+)",
            output))

        for index, label, path in re.findall(
                r"^\s*(\d+)\s*:\s*(.*?)\s+\((/[^)\r\n]+)\)\s*$",
                output, re.MULTILINE):
            path = path.strip()
            handler = handlers.get(path, "unknown")

            if handler == "uvcvideo":
                continue

            cameras.append((int(index), label.strip(), path, handler))

    except (subprocess.SubprocessError, OSError) as error:
        print(f"libcamera camera enumeration failed: {error}", flush=True)

    return cameras


class ImxDMSLauncher:
    """
    i.MX DMS launcher
    """

    def __init__(self):
        # Obtain GUI settings and configurations
        glade_file = cur_path + "/imx_dms_demo.glade"

        self.builder = gtk.Builder()
        self.builder.add_from_file(glade_file)
        self.builder.connect_signals(self)

        # Create instances of widgets
        self.sources_list = self.builder.get_object("sources-list")
        self.backend_list = self.builder.get_object("backend-list")
        self.resolution_list = self.builder.get_object("resolution-list")
        self.run_button = self.builder.get_object("run-button")
        self.status_bar = self.builder.get_object("status-bar")
        self.about_button = self.builder.get_object("about-button")
        self.about_dialog = self.builder.get_object("about-dialog")
        self.progress_bar = self.builder.get_object("progress-bar")

        # Progress bar config
        self.pulsing = False
        self.timeout_id = None
        self.progress_bar.set_show_text(False)

        # Get main application window
        window = self.builder.get_object("main-window")

        self.platform = None
        self.cache_enable = ""

        # Identify Neutron SoCs explicitly; their compiled models are not interchangeable.
        if os.path.exists("/usr/lib/libvx_delegate.so"):
            self.platform = "i.MX8MP"
            self.cache_enable = (
                "VIV_VX_ENABLE_CACHE_GRAPH_BINARY='1' "
                + "VIV_VX_CACHE_BINARY_GRAPH_DIR=/opt/gopoint-apps/downloads "
            )
        elif os.path.exists("/usr/lib/libethosu_delegate.so"):
            self.platform = "i.MX93"
        elif os.path.exists("/usr/lib/libneutron_delegate.so"):
            soc_id = subprocess.check_output(
                ["cat", "/sys/devices/soc0/soc_id"]
            ).decode("utf-8").strip()
            if soc_id == "i.MX937":
                self.platform = "i.MX937"
            elif "i.MX952" in soc_id:
                self.platform = "i.MX952"
            else:
                self.platform = "i.MX95"
        else:
            print("Target is not supported!")
            sys.exit()

        # Define names of info image
        if self.platform == "i.MX8MP":
            self.info_image = "imx8mp_dms_info.jpeg"
        elif self.platform == "i.MX93":
            self.info_image = "imx93_dms_info.jpeg"
        elif self.platform == "i.MX95":
            self.info_image = "imx95_dms_info.jpeg"
        elif self.platform == "i.MX952":
            self.info_image = "imx952_dms_info.jpeg"
        elif self.platform == "i.MX937":
            self.info_image = "imx937_dms_info.jpeg"
        else:
            print("Target is not supported!")
            sys.exit()

        # Define names of models
        self.face_detection_model = "face_detection_ptq.tflite"
        self.face_landmark_model = "face_landmark_ptq.tflite"
        self.iris_landmark_model = "iris_landmark_ptq.tflite"
        self.smk_call_detection_model = "yolov4_tiny_smk_call.tflite"

        # Obtain available devices.
        #
        # Each entry maps the label shown in the combo box to the
        # (cam_type, device) pair dms_demo.py needs, so the camera backend
        # travels with the selection instead of being guessed later.
        self.device_map = {}
        labels = []

        # get_video_devices() filters out nodes that cannot capture: a USB webcam
        # adds a metadata-only node, and the i.MX ISI capture node exists even
        # when no sensor is fitted. Selecting either makes the pipeline fail at
        # start-up, so they must not appear in the list.
        for device in utils.get_video_devices():
            self.device_map[device] = ("v4l2", device)
            labels.append(device)

        # CSI cameras reachable through libcamera directly. Only one process
        # at a time can use these, so prefer the PipeWire entry below when
        # DMS and OMS have to run together.
        for index, cam_label, path, handler in get_libcamera_cameras():
            label = f"libcamera{index}: {cam_label} [{handler}]"
            self.device_map[label] = ("libcamera", path)
            labels.append(label)
            print(f"{label} -> libcamera:{path}", flush=True)

        # PipeWire cameras last, so the existing "select the final entry"
        # behaviour below preselects one when available without having to
        # change that rule. PipeWire is the path that lets DMS and OMS share
        # a sensor. Node names are discovered at startup, so nothing is
        # hardcoded and this works with any sensor on any bus.
        for node_name, dt_path, description in get_pipewire_cameras():
            # every sensor on a board tends to report the same
            # node.description, so the device-tree path is the only useful
            # discriminator between two identical cameras
            location = dt_path.split("/")[3] if "/" in dt_path else node_name
            label = f"PipeWire: {description} [{location}]"
            self.device_map[label] = ("pipewire", node_name)
            labels.append(label)
            print(f"{label} -> pipewire:{node_name}", flush=True)

        for label in labels:
            self.sources_list.append_text(label)

        # Guard the index: set_active(-1) on an empty list clears the selection
        # instead of choosing anything, which used to hide the "no camera" case.
        if labels:
            self.sources_list.set_active(len(labels) - 1)
        else:
            self.sources_list.append_text("No camera found")
            self.sources_list.set_active(0)
            self.status_bar.set_text(
                "No usable camera found.\n"
                "If a PipeWire camera was skipped for having no formats, "
                "check that wireplumber can load the libcamera IPA."
            )

        # Obtain backend
        self.backend_list.append_text("NPU")
        self.backend_list.append_text("CPU")
        self.backend_list.set_active(0)

        # Obtian display resolution
        resolutions = [
            "1920x1080",
            "1280x720",
            "800x600",
            "720x480",
        ]

        for resolution in resolutions:
            self.resolution_list.append_text(resolution)
        self.resolution_list.set_active(0)

        self.run_button.connect("clicked", self.start)

        window.connect("delete-event", gtk.main_quit)
        window.show()

    def about_button_activate(self, widget):
        """
        Function to handle about dialog window
        """
        self.about_dialog.run()
        time.sleep(1)
        self.about_dialog.hide()
        return True

    def on_timeout(self):
        """
        Function to handle progress bar
        """
        if self.pulsing:
            self.progress_bar.set_show_text(True)
            self.progress_bar.pulse()
            return True
        self.progress_bar.set_show_text(False)
        self.progress_bar.set_fraction(0.0)
        return False

    def set_widgets_sensitive(self, sensitive):
        """
        Helper function to set widget sensitivity from main thread
        """
        self.run_button.set_sensitive(sensitive)
        self.sources_list.set_sensitive(sensitive)
        self.backend_list.set_sensitive(sensitive)
        self.resolution_list.set_sensitive(sensitive)

    def start(self, widget):
        """
        Function to handle Run button click on the main GTK thread

        Reads all widget values on the main thread, then launches the
        worker thread. Accessing GTK widgets from a background thread is
        not safe and can cause intermittent crashes.
        """
        # Disable widgets on the main thread
        self.set_widgets_sensitive(False)

        label = self.sources_list.get_active_text()
        backend = self.backend_list.get_active_text()
        resolution = self.resolution_list.get_active_text()

        # Resolve the camera backend here, still on the main thread, so the
        # worker never has to touch a widget.
        cam_type, device = self.device_map.get(label, ("v4l2", label))

        print(f"Selected camera: {label} -> {cam_type}: {device}", flush=True)

        self._start_worker(device, cam_type, backend, resolution)
        return True

    @threaded
    def _start_worker(self, device, cam_type, backend, resolution):
        """
        Worker function to start and run i.MX DMS demo off the main thread
        """
        self.pulsing = True

        self.timeout_id = GLib.timeout_add(50, self.on_timeout)

        GLib.idle_add(self.status_bar.set_text, "Downloading models...")

        # Download result in a list
        download_result = []

        # Download assets
        model_face_detection = utils.download_file(self.face_detection_model)
        download_result.append(model_face_detection)
        model_face_landmark = utils.download_file(self.face_landmark_model)
        download_result.append(model_face_landmark)
        model_iris_landmark = utils.download_file(self.iris_landmark_model)
        download_result.append(model_iris_landmark)
        model_smk_call_detection = utils.download_file(self.smk_call_detection_model)
        download_result.append(model_smk_call_detection)
        info_image_s = utils.download_file(self.info_image)
        download_result.append(info_image_s)

        if self.platform in ("i.MX95", "i.MX952", "i.MX937") and backend == "NPU":
            suffix = "" if self.platform == "i.MX95" else "_" + self.platform[4:]
            for model in (
                "face_detection_ptq",
                "face_landmark_ptq",
                "iris_landmark_ptq",
                "yolov4_tiny_smk_call",
            ):
                download_result.append(
                    utils.download_file(f"{model}_neutron{suffix}.tflite")
                )

        # Handle errors during download if present
        if -1 in download_result:
            self.pulsing = False
            GLib.idle_add(
                self.status_bar.set_text,
                "Cannot find files!\n"
                "Make sure required files are available in downloads database!",
            )
            GLib.idle_add(self.set_widgets_sensitive, True)
            return False
        if -2 in download_result:
            self.pulsing = False
            GLib.idle_add(
                self.status_bar.set_text,
                "Download failed!\n"
                "Please make sure you have internet connection on the target and try again.",
            )
            GLib.idle_add(self.set_widgets_sensitive, True)
            return False

        if -3 in download_result:
            self.pulsing = False
            GLib.idle_add(
                self.status_bar.set_text,
                "Downloaded corrupted file!\n"
                "Please clean /opt/gopoint-apps/downloads and try to download again.",
            )
            GLib.idle_add(self.set_widgets_sensitive, True)
            return False

        GLib.idle_add(self.status_bar.set_text, "Loading models to cache...")

        # Load models and save graphs on cache
        if self.platform == "i.MX8MP" and backend == "NPU":
            GLib.idle_add(
                self.status_bar.set_text,
                "Warming up face detection model and save to cache...",
            )

            try:
                subprocess.run(
                    self.cache_enable
                    + " /usr/bin/tensorflow-lite-*/examples/benchmark_model "
                    "--graph=/opt/gopoint-apps/downloads/"
                    + self.face_detection_model
                    + " --external_delegate_path=/usr/lib/libvx_delegate.so",
                    shell=True,
                    check=True,
                )
            except subprocess.CalledProcessError as e:
                print(f"Error running face detection benchmark: {e}")
                GLib.idle_add(self.set_widgets_sensitive, True)
                return False

            GLib.idle_add(
                self.status_bar.set_text,
                "Warming up face landmark model and save to cache...",
            )

            try:
                subprocess.run(
                    self.cache_enable
                    + " /usr/bin/tensorflow-lite-*/examples/benchmark_model "
                    "--graph=/opt/gopoint-apps/downloads/"
                    + self.face_landmark_model
                    + " --external_delegate_path=/usr/lib/libvx_delegate.so",
                    shell=True,
                    check=True,
                )
            except subprocess.CalledProcessError as e:
                print(f"Error running face landmark benchmark: {e}")
                GLib.idle_add(self.set_widgets_sensitive, True)
                return False

            GLib.idle_add(
                self.status_bar.set_text,
                "Warming up iris landmark model and save to cache...",
            )

            try:
                subprocess.run(
                    self.cache_enable
                    + " /usr/bin/tensorflow-lite-*/examples/benchmark_model "
                    "--graph=/opt/gopoint-apps/downloads/"
                    + self.iris_landmark_model
                    + " --external_delegate_path=/usr/lib/libvx_delegate.so",
                    shell=True,
                    check=True,
                )
            except subprocess.CalledProcessError as e:
                print(f"Error running iris landmark benchmark: {e}")
                GLib.idle_add(self.set_widgets_sensitive, True)
                return False

            GLib.idle_add(
                self.status_bar.set_text,
                "Warming up smk/call detection model and save to cache...",
            )

            try:
                subprocess.run(
                    self.cache_enable
                    + " /usr/bin/tensorflow-lite-*/examples/benchmark_model "
                    "--graph=/opt/gopoint-apps/downloads/"
                    + self.smk_call_detection_model
                    + " --external_delegate_path=/usr/lib/libvx_delegate.so",
                    shell=True,
                    check=True,
                )
            except subprocess.CalledProcessError as e:
                print(f"Error running smk/call detection benchmark: {e}")
                GLib.idle_add(self.set_widgets_sensitive, True)
                return False

        if self.platform == "i.MX93" and backend == "NPU":
            # overwrite models name if backend is NPU for imx93
            face_detection_vela_model = "face_detection_ptq_vela.tflite"
            face_landmark_vela_model = "face_landmark_ptq_vela.tflite"
            iris_landmark_vela_model = "iris_landmark_ptq_vela.tflite"
            smk_call_detection_vela_model = "yolov4_tiny_smk_call_vela.tflite"

            if not os.path.exists(
                "/opt/gopoint-apps/downloads/" + face_detection_vela_model
            ):
                GLib.idle_add(
                    self.status_bar.set_text,
                    "Compiling and saving face detection model to cache...",
                )

                try:
                    subprocess.run(
                        "vela /opt/gopoint-apps/downloads/"
                        + self.face_detection_model
                        + " --output-dir=/opt/gopoint-apps/downloads/",
                        shell=True,
                        check=True,
                    )
                except subprocess.CalledProcessError as e:
                    print(f"Error compiling face detection model: {e}")
                    GLib.idle_add(self.set_widgets_sensitive, True)
                    return False

            if not os.path.exists(
                "/opt/gopoint-apps/downloads/" + face_landmark_vela_model
            ):
                GLib.idle_add(
                    self.status_bar.set_text,
                    "Compiling and saving face landmark model to cache...",
                )

                try:
                    subprocess.run(
                        "vela /opt/gopoint-apps/downloads/"
                        + self.face_landmark_model
                        + " --output-dir=/opt/gopoint-apps/downloads/",
                        shell=True,
                        check=True,
                    )
                except subprocess.CalledProcessError as e:
                    print(f"Error compiling face landmark model: {e}")
                    GLib.idle_add(self.set_widgets_sensitive, True)
                    return False

            if not os.path.exists(
                "/opt/gopoint-apps/downloads/" + iris_landmark_vela_model
            ):
                GLib.idle_add(
                    self.status_bar.set_text,
                    "Compiling and saving iris landmark model to cache...",
                )

                try:
                    subprocess.run(
                        "vela /opt/gopoint-apps/downloads/"
                        + self.iris_landmark_model
                        + " --output-dir=/opt/gopoint-apps/downloads/",
                        shell=True,
                        check=True,
                    )
                except subprocess.CalledProcessError as e:
                    print(f"Error compiling iris landmark model: {e}")
                    GLib.idle_add(self.set_widgets_sensitive, True)
                    return False

            if not os.path.exists(
                "/opt/gopoint-apps/downloads/" + smk_call_detection_vela_model
            ):
                GLib.idle_add(
                    self.status_bar.set_text,
                    "Compiling and saving smk/call detection model to cache...",
                )

                try:
                    subprocess.run(
                        "vela /opt/gopoint-apps/downloads/"
                        + self.smk_call_detection_model
                        + " --output-dir=/opt/gopoint-apps/downloads/",
                        shell=True,
                        check=True,
                    )
                except subprocess.CalledProcessError as e:
                    print(f"Error compiling smk/call detection model: {e}")
                    GLib.idle_add(self.set_widgets_sensitive, True)
                    return False

        GLib.idle_add(self.status_bar.set_text, "Models are ready!")
        self.pulsing = False

        GLib.idle_add(
            self.status_bar.set_text,
            "Running i.MX DMS",
        )

        try:
            # pw-dump and pipewiresrc both need XDG_RUNTIME_DIR to find the
            # PipeWire socket, and libcamera needs the handler match list.
            env = os.environ.copy()
            env["LIBCAMERA_PIPELINES_MATCH_LIST"] = LIBCAMERA_MATCH_LIST
            env.setdefault("XDG_RUNTIME_DIR", "/run/user/0")

            subprocess.run(
                self.cache_enable
                + "python3 "
                + cur_path
                + "/dms_demo.py"
                + " --device="
                + device
                + " --cam_type="
                + cam_type
                + " --backend="
                + backend
                + " --model_path=/opt/gopoint-apps/downloads"
                + " --resolution="
                + resolution,
                shell=True,
                check=True,
                capture_output=True,
                env=env,
            )
        except subprocess.CalledProcessError as e:
            print(f"Error running DMS demo: {e}")
            GLib.idle_add(self.status_bar.set_text, "Error running DMS demo")
        finally:
            # Always re-enable widgets when done
            GLib.idle_add(self.set_widgets_sensitive, True)

        return True


if __name__ == "__main__":
    main = ImxDMSLauncher()
    gtk.main()
