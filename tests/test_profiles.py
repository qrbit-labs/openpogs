"""Tests of profiles (openpogs.profiles): saving a setup and loading it into another System."""

import json
import logging
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import openpogs
from openpogs.profiles import Profiles, apply_profile, get_profile

logging.disable(logging.WARNING)  # Keep test output readable

LOCATION = (37.98, 23.73, 100)


class ProfileTestCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.profiles = Profiles(self.folder / 'profiles')

    def new_system(self):
        system = openpogs.System(data_folder=self.folder, debug_folder=self.folder)
        self.addCleanup(system.deinitialize)
        return system

    def set_up(self):
        system = self.new_system()
        system.add_mount(model='sim', identity='mount', name='My mount').max_rate = (1, 2)
        system.add_coarse_camera(model='sim', identity='coarse').plate_scale = 5.5
        system.add_star_camera_from_coarse()
        system.add_fine_camera(model='sim', identity='fine').flip_x = True
        system.alignment.set_location_lat_lon(*LOCATION)
        system.alignment.set_alignment_enu()
        system.control_loop_thread.CCL_P = 1.25
        system.coarse_track_thread.spot_tracker.crop = (128, 256)
        return system

    def copy(self, profile):
        """As it is after saving and loading."""
        self.profiles.save('x', profile)
        return self.profiles.load('x')


class TestProfiles(ProfileTestCase):
    def test_names(self):
        self.assertEqual(self.profiles.names(), [])
        for name in ('b', 'Roof, 8 inch', 'Νέο'):
            self.profiles.save(name, {'version': 1})
        self.assertEqual(self.profiles.names(), ['b', 'Roof, 8 inch', 'Νέο'])
        self.profiles.delete('b')
        self.assertEqual(len(self.profiles.names()), 2)
        for name in ('', '../x', 'a/b', 'a\\b', '.x', 'x ', 'a:b'):
            with self.assertRaises(ValueError, msg=name):
                self.profiles.save(name, {'version': 1})

    def test_unusable_files(self):
        self.profiles.save('x', {'version': 99})
        with self.assertRaisesRegex(ValueError, 'another version'):
            self.profiles.load('x')
        (self.profiles.folder / 'x.json').write_text('{"version":')
        with self.assertRaisesRegex(ValueError, 'damaged'):
            self.profiles.load('x')

    def test_failed_save_keeps_old(self):
        self.profiles.save('x', {'version': 1, 'a': 1})
        with mock.patch('os.replace', side_effect=OSError), self.assertRaises(OSError):
            self.profiles.save('x', {'version': 1, 'a': 2})
        self.assertEqual(self.profiles.load('x')['a'], 1)


class TestApply(ProfileTestCase):
    def test_round_trip(self):
        profile = self.copy(get_profile(self.set_up()))
        system = self.new_system()
        self.assertEqual(apply_profile(system, profile), [])
        self.assertEqual((system.mount.name, system.mount.max_rate), ('My mount', (1, 2)))
        self.assertEqual(system.coarse_camera.plate_scale, 5.5)
        self.assertIs(system.star_camera, system.coarse_camera)
        self.assertTrue(system.fine_camera.flip_x)
        self.assertEqual(system.alignment.method, 'enu')
        self.assertAlmostEqual(system.control_loop_thread.CCL_P, 1.25)
        self.assertEqual(tuple(system.coarse_track_thread.spot_tracker.crop), (128, 256))
        again = get_profile(system)
        self.assertEqual(again['devices'], profile['devices'])
        for a, b in zip(again['location'], profile['location']):
            self.assertAlmostEqual(a, b, places=5)

    def test_plate_scale_with_binning(self):
        with mock.patch.object(type(self.set_up().coarse_camera), 'binning', 2):
            system = self.set_up()  # With a plate scale of 5.5, which is read as 11
            self.assertEqual(system.coarse_camera.plate_scale, 11)
            profile = self.copy(get_profile(system))
            self.assertEqual(profile['devices']['coarse_camera']['settings']['plate_scale'], 5.5)
            for new in (self.new_system(), system):
                self.assertEqual(apply_profile(new, profile), [])
                self.assertEqual(new.coarse_camera.plate_scale, 11)

    def test_connected_devices_stay_connected(self):
        system = self.set_up()
        profile = self.copy(get_profile(system))
        devices = (system.mount, system.coarse_camera, system.star_camera, system.fine_camera)
        system.mount.max_rate = 3
        self.assertEqual(apply_profile(system, profile), [])
        for old, new in zip(devices, (system.mount, system.coarse_camera, system.star_camera, system.fine_camera)):
            self.assertIs(old, new)
            self.assertTrue(new.is_init)
        self.assertEqual(system.mount.max_rate, (1, 2))

    def test_device_that_does_not_connect(self):
        profile = self.copy(get_profile(self.set_up()))
        system = self.new_system()
        with mock.patch.object(system, 'add_mount', side_effect=AssertionError('no such port')):
            self.assertEqual(apply_profile(system, profile), ['Mount: no such port'])
        self.assertIsNone(system.mount)
        self.assertTrue(system.coarse_camera.is_init and system.fine_camera.is_init)

    def test_star_camera_no_longer_linked(self):
        system = self.set_up()
        profile = self.copy(get_profile(system))
        profile['devices']['star_camera'] = dict(profile['devices']['coarse_camera'], identity='fine')
        self.assertEqual(apply_profile(system, profile), [])
        self.assertIsNot(system.star_camera, system.coarse_camera)
        self.assertTrue(system.star_camera.is_init and system.coarse_camera.is_init)
        profile['devices']['star_camera'] = 'coarse_camera'  # And back
        self.assertEqual(apply_profile(system, profile), [])
        self.assertIs(system.star_camera, system.coarse_camera)
        self.assertTrue(system.coarse_camera.is_init)

    def test_devices_not_in_profile_are_removed(self):
        system = self.set_up()
        profile = self.copy(get_profile(system))
        del profile['devices']['fine_camera'], profile['devices']['star_camera']
        self.assertEqual(apply_profile(system, profile), [])
        self.assertIsNone(system.fine_camera)
        self.assertIsNone(system.star_camera)
        self.assertTrue(system.coarse_camera.is_init)

    def test_star_alignment(self):
        system = self.set_up()
        system.alignment._method = 'observations'
        matrix = system.alignment._MX_itrf2mnt
        profile = self.copy(get_profile(system))
        self.assertIsNone(profile['alignment'])
        apply_profile(system, profile)  # Same mount and place
        self.assertIs(system.alignment._MX_itrf2mnt, matrix)
        profile['location'][0] += 1
        apply_profile(system, profile)
        self.assertEqual(system.alignment.method, 'enu')  # The mount's angles, not checked
        self.assertIsNone(system.alignment.check)

    def test_does_not_move_mount_or_load_while_tracking(self):
        system = self.set_up()
        profile = get_profile(system)
        with mock.patch.object(type(system.mount), '_set_rate_alt_az') as move:
            apply_profile(system, profile)
        move.assert_not_called()
        with mock.patch.object(type(system.control_loop_thread), 'is_running', True):
            with self.assertRaisesRegex(AssertionError, 'Stop tracking'):
                apply_profile(system, profile)

    def test_everything_can_be_saved(self):
        profile = get_profile(self.set_up())
        json.dumps(profile, allow_nan=False)
        loop = openpogs.ControlLoopThread.available_properties.fget(None)
        self.assertEqual(sorted(profile['tracking']['control_loop']), sorted(loop))


if __name__ == '__main__':
    unittest.main()
