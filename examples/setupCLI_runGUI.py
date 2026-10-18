"""
Example of how to set up the telescope with the CLI before starting GUI.

This is the setup ESA used with pypogs: two FLIR (Point Grey) cameras, a coarse one also used as the star camera
and a fine one, and a Celestron mount. Change the settings below to your own hardware and location first. Images
are saved in the folder saved_images next to this script.
"""
import sys
from pathlib import Path
sys.path.append(str(Path(__file__).resolve().parent.parent))

import pypogs

# Your hardware and location
COARSE_CAMERA_SERIAL = '18285284'  # Serial number printed on the camera (and shown in SpinView)
FINE_CAMERA_SERIAL = '18285254'
MOUNT_PORT = 0  # Serial port name, e.g. 'COM3' or '/dev/ttyUSB0', or a number: 0 for the first available port
LOCATION = (52.2155, 4.4194, 45)  # Latitude, longitude (degrees) and height (m): ESTEC football field (0m MSL)
IMAGE_FOLDER = Path(__file__).resolve().parent / 'saved_images'

system = pypogs.System()
try:
    # LOAD
    system.add_coarse_camera(model='ptgrey', identity=COARSE_CAMERA_SERIAL)
    system.add_star_camera_from_coarse()
    system.add_fine_camera(model='ptgrey', identity=FINE_CAMERA_SERIAL)
    system.add_mount(model='celestron', identity=MOUNT_PORT)
    system.alignment.set_location_lat_lon(lat=LOCATION[0], lon=LOCATION[1], height=LOCATION[2])

    # COARSE/STAR
    system.coarse_camera.exposure_time = 1 #450
    system.coarse_camera.gain = 0
    system.coarse_camera.frame_rate = 2
    system.coarse_camera.binning = 2
    system.coarse_camera.plate_scale = 20.3
    system.coarse_track_thread.goal_x_y = [0, 0]
    system.coarse_track_thread.spot_tracker.max_search_radius = 500
    system.coarse_track_thread.spot_tracker.min_search_radius = 200
    system.coarse_track_thread.spot_tracker.crop = (256,256)
    system.coarse_track_thread.spot_tracker.spot_min_sum = 500
    system.coarse_track_thread.spot_tracker.bg_subtract_mode = 'local_median'
    system.coarse_track_thread.spot_tracker.sigma_mode = 'local_median_abs'
    system.coarse_track_thread.spot_tracker.fails_to_drop = 10
    system.coarse_track_thread.spot_tracker.smoothing_parameter = 8
    system.coarse_track_thread.spot_tracker.rmse_smoothing_parameter = 8
    system.coarse_track_thread.feedforward_threshold = 10
    system.coarse_track_thread.img_save_frequency = 1
    system.coarse_track_thread.image_folder = IMAGE_FOLDER

    # FINE
    system.fine_camera.exposure_time = 20
    system.fine_camera.gain = 0
    system.fine_camera.frame_rate = 10
    system.fine_camera.binning = 2
    system.fine_camera.plate_scale = .30
    system.fine_camera.flip_x = True
    system.fine_track_thread.spot_tracker.max_search_radius = 100
    system.fine_track_thread.spot_tracker.min_search_radius = 10
    system.fine_track_thread.spot_tracker.crop = (256,256)
    system.fine_track_thread.spot_tracker.spot_min_sum = 500
    system.fine_track_thread.spot_tracker.image_th = 50
    system.fine_track_thread.spot_tracker.bg_subtract_mode = 'global_median'
    system.fine_track_thread.spot_tracker.fails_to_drop = 20
    system.fine_track_thread.spot_tracker.smoothing_parameter = 20
    system.fine_track_thread.spot_tracker.rmse_smoothing_parameter = 20
    system.fine_track_thread.spot_tracker.spot_max_axis_ratio = None
    system.fine_track_thread.feedforward_threshold = 5
    system.fine_track_thread.img_save_frequency = 1
    system.fine_track_thread.image_folder = IMAGE_FOLDER

    # FEEDBACK
    system.control_loop_thread.integral_max_add = 30
    system.control_loop_thread.integral_max_subtract = 30
    system.control_loop_thread.integral_min_rate = 5
    system.control_loop_thread.OL_P = 1
    system.control_loop_thread.OL_I = 10
    system.control_loop_thread.OL_speed_limit = 4*3600
    system.control_loop_thread.CCL_P = 1
    system.control_loop_thread.CCL_I = 5
    system.control_loop_thread.CCL_speed_limit = 360
    system.control_loop_thread.CCL_transition_th = 100
    system.control_loop_thread.FCL_P = 2
    system.control_loop_thread.FCL_I = 5
    system.control_loop_thread.FCL_speed_limit = 180
    system.control_loop_thread.FCL_transition_th = 50
    system.control_loop_thread.CTFSP_spacing = 100
    system.control_loop_thread.CTFSP_speed = 50
    system.control_loop_thread.CTFSP_max_radius = 500
    system.control_loop_thread.CTFSP_transition_th = 20
    system.control_loop_thread.CTFSP_auto_update_CCL_goal = True
    system.control_loop_thread.CTFSP_auto_update_CCL_goal_th = 10
    system.control_loop_thread.CTFSP_disable_after_goal_update = True

    pypogs.GUI(system, 500)
except Exception:
    raise
finally:
    system.deinitialize()
