#!/usr/bin/env python3
"""fpvos-fan against a stand-in sysfs: stock's 80 % until SYSTEM > Fan is SMART;
then the speed follows the temperature, comes back after pwm_ctl.sh, and is
stock's when the temperature cannot be known."""
import os
from pathlib import Path
import signal
import subprocess
import tempfile
import time
import unittest

BOARD = Path(__file__).resolve().parents[1]
SCRIPT = BOARD / 'rootfs-overlay/usr/sbin/fpvos-fan'
CONF = BOARD / 'rootfs-overlay/etc/default/fpvos-fan'


class Fan(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.d = Path(tmp.name).resolve()
        self.sys = self.d / 'sys'
        self.conf = self.d / 'conf'
        self.conf.write_text(CONF.read_text())
        self.mode = self.d / 'mode'
        self.mode.write_text('smart\n')
        self.radio = self.d / 'radio'
        self.other = self.chip(0, 'fdd70000.pwm')
        self.fan = self.chip(1, 'fe6e0000.pwm')
        for n, kind in enumerate(('gpu-thermal', 'soc-thermal')):
            z = self.sys / f'class/thermal/thermal_zone{n}'
            z.mkdir(parents=True)
            (z / 'type').write_text(kind + '\n')
            (z / 'temp').write_text('90000\n')
        self.zone = z
        self.temp(45)

    def chip(self, n, device):
        dev = self.sys / 'devices/platform' / device
        dev.mkdir(parents=True)
        chip = self.sys / f'class/pwm/pwmchip{n}'
        (chip / 'pwm0').mkdir(parents=True)
        (chip / 'device').symlink_to(dev)
        for name, value in (('period', '40000'), ('duty_cycle', '32000'),
                            ('enable', '1'), ('polarity', 'normal')):
            (chip / 'pwm0' / name).write_text(value + '\n')
        return chip / 'pwm0'

    def temp(self, c):
        # In one step, as sysfs answers: never a file cut short.
        new = self.zone / 'new'
        new.write_text(f'{c * 1000}\n')
        new.replace(self.zone / 'temp')

    def radio_temp(self, c, age=0):
        up = int(float(Path('/proc/uptime').read_text().split()[0]))
        new = self.d / 'radio.new'
        new.write_text(f'{c * 10 + 4} {up - age}\n')
        new.replace(self.radio)

    def start(self):
        env = dict(os.environ, FPVOS_FAN_SYSFS=str(self.sys), FPVOS_FAN_EVERY='0.02',
                   FPVOS_FAN_CONF=str(self.conf), FPVOS_FAN_MODE=str(self.mode),
                   FPVOS_FAN_RADIO=str(self.radio))
        p = subprocess.Popen(['sh', str(SCRIPT)], env=env, stderr=subprocess.PIPE, text=True)
        self.addCleanup(p.stderr.close); self.addCleanup(p.wait); self.addCleanup(p.kill)
        return p

    def percent(self):
        text = (self.fan / 'duty_cycle').read_text().strip()
        return int(text) / 400 if text else None

    def assertSettles(self, want):
        end = time.time() + 5
        while time.time() < end and self.percent() != want:
            time.sleep(0.01)
        time.sleep(0.2)
        self.assertEqual(self.percent(), want)

    def test_follows_the_temperature(self):
        self.start()
        for c, want in ((45, 40), (50, 40), (65, 80), (70, 90), (75, 100), (95, 100), (30, 40)):
            with self.subTest(c=c):
                self.temp(c)
                self.assertSettles(want)
        self.assertEqual((self.other / 'duty_cycle').read_text(), '32000\n')

    def test_the_hotter_of_the_two_decides(self):
        self.start()
        self.assertSettles(40)
        for soc, radio, want in ((45, 56, 40), (45, 60, 40), (45, 65, 60), (45, 70, 80), (45, 80, 100),
                                 (65, 50, 80), (65, 65, 80), (75, 20, 100), (45, 20, 40)):
            with self.subTest(soc=soc, radio=radio):
                self.temp(soc); self.radio_temp(radio)
                self.assertSettles(want)
        self.radio_temp(70); self.assertSettles(80)
        self.radio_temp(68); self.assertSettles(80)     # 3 degrees, as for the SoC
        self.radio_temp(67); self.assertSettles(68)
        self.mode.write_text('fixed\n'); self.radio_temp(90); self.assertSettles(80)

    def test_an_old_or_odd_radio_temperature_is_left_out(self):
        self.start()
        self.radio_temp(80); self.assertSettles(100)
        self.radio_temp(80, age=30); self.assertSettles(40)
        self.radio_temp(80); self.assertSettles(100)
        self.radio.unlink(); self.assertSettles(40)
        for bad in ('', 'junk\n', '800\n', '800 x\n', '-5 1\n', '99999 1\n', '800 99999999999\n'):
            with self.subTest(bad=bad):
                self.radio.write_text(bad)
                self.assertSettles(40)

    def test_the_radio_does_not_stand_in_for_the_soc(self):
        self.start()
        self.radio_temp(50)
        (self.zone / 'temp').unlink()
        self.assertSettles(80)

    def test_the_menu_switches_it_while_it_runs(self):
        self.mode.unlink()
        self.start()
        self.assertSettles(80)          # kestrel-gnd has not said yet
        self.mode.write_text('smart\n'); self.assertSettles(40)
        self.mode.write_text('fixed\n'); self.assertSettles(80)
        self.temp(95); self.assertSettles(80)
        self.mode.write_text('smart\n'); self.assertSettles(100)

    def test_slows_only_when_3_degrees_cooler(self):
        self.start()
        self.temp(65); self.assertSettles(80)
        self.temp(63); self.assertSettles(80)
        self.temp(62); self.assertSettles(72)

    def test_comes_back_after_pwm_ctl(self):
        self.start()
        self.assertSettles(40)
        (self.fan / 'enable').write_text('0\n')
        (self.fan / 'duty_cycle').write_text('32000\n')
        self.assertSettles(40)
        self.assertEqual((self.fan / 'enable').read_text(), '1\n')

    def test_stock_speed_without_a_temperature(self):
        self.start()
        self.assertSettles(40)
        for bad in ('', 'junk\n', '-5000\n', '0\n', '200000\n'):
            with self.subTest(bad=bad):
                (self.zone / 'temp').write_text(bad)
                self.assertSettles(80)
                self.temp(45); self.assertSettles(40)
        (self.zone / 'temp').unlink()
        self.assertSettles(80)

    def test_stock_speed_when_stopped(self):
        p = self.start()
        self.assertSettles(40)
        p.send_signal(signal.SIGTERM)
        self.assertEqual(p.wait(5), 0)
        self.assertEqual(self.percent(), 80)

    def test_an_unset_output_is_set_up(self):
        (self.fan / 'period').write_text('0\n')
        (self.fan / 'duty_cycle').write_text('0\n')
        (self.fan / 'enable').write_text('0\n')
        self.start()
        self.assertSettles(40)
        self.assertEqual((self.fan / 'period').read_text(), '40000\n')
        self.assertEqual((self.fan / 'enable').read_text(), '1\n')

    def test_minimum_from_the_file(self):
        self.conf.write_text('FAN_MIN=30\n')
        self.start()
        self.assertSettles(30)

    def test_a_bad_file_means_the_defaults(self):
        for text in ('FAN_MIN=0\n', 'FAN_MIN=x\n', 'FAN_HOT=60\n', 'FAN_HOT=\n', 'RADIO_WARM=90\n', 'RADIO_HOT=x\n'):
            with self.subTest(text=text):
                self.conf.write_text(text)
                p = self.start()
                self.assertSettles(40)
                p.terminate(); p.wait(5)

    def test_waits_for_the_controller(self):
        link = self.fan.parent / 'device'
        dev = link.readlink(); link.unlink()
        p = self.start()
        time.sleep(0.2)
        self.assertIsNone(p.poll())
        link.symlink_to(dev)
        self.assertSettles(40)


if __name__ == '__main__':
    unittest.main()
