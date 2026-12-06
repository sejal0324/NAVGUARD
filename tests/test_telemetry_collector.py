import csv
import os
import subprocess
import sys
from pathlib import Path

import pytest
from pymavlink.dialects.v20 import common as mavlink2

import telemetry_collector as tc


def _with_src(msg, sys_id=1, comp_id=1):
    msg._header.srcSystem = sys_id
    msg._header.srcComponent = comp_id
    return msg


def test_gps_raw_int_conversions_and_distinct_columns():
    msg = _with_src(
        mavlink2.MAVLink_gps_raw_int_message(
            time_usec=2_481_200_000,
            fix_type=3,
            lat=473979714,
            lon=85461641,
            alt=488155,
            eph=70,
            epv=110,
            vel=250,
            cog=12345,
            satellites_visible=10,
            alt_ellipsoid=535200,
            h_acc=700,
            v_acc=1100,
            vel_acc=50,
            hdg_acc=0,
            yaw=36000,
        )
    )

    row = tc.create_row(
        msg, received_at_utc="2026-12-06T16:00:00+00:00", received_mono_ns=123456
    )

    assert row["message_type"] == "GPS_RAW_INT"
    assert row["src_system"] == 1
    assert row["src_component"] == 1
    assert row["time_usec"] == 2_481_200_000
    assert row["time_usec_domain"] == "boot_us"
    assert row["time_boot_ms"] is None
    assert row["gps_latitude_deg"] == pytest.approx(47.3979714)
    assert row["gps_longitude_deg"] == pytest.approx(8.5461641)
    assert row["gps_altitude_m"] == pytest.approx(488.155)
    assert row["gps_alt_ellipsoid_m"] == pytest.approx(535.2)
    assert row["gps_fix_type"] == 3
    assert row["gps_position_valid"] is True
    assert row["satellites_visible"] == 10
    assert row["gps_hdop"] == pytest.approx(0.7)
    assert row["gps_vdop"] == pytest.approx(1.1)
    assert row["gps_h_acc_m"] == pytest.approx(0.7)
    assert row["gps_v_acc_m"] == pytest.approx(1.1)
    assert row["gps_vel_acc_mps"] == pytest.approx(0.05)
    assert row["gps_velocity_mps"] == pytest.approx(2.5)
    assert row["gps_course_deg"] == pytest.approx(123.45)
    assert row["gps_yaw_deg"] == pytest.approx(360.0)
    assert row["gpos_latitude_deg"] is None


def test_gps_raw_int_sentinels_and_unix_epoch_domain():
    epoch_us = 1_796_570_000_000_000
    msg = _with_src(
        mavlink2.MAVLink_gps_raw_int_message(
            time_usec=epoch_us,
            fix_type=1,
            lat=0,
            lon=0,
            alt=0,
            eph=65535,
            epv=65535,
            vel=65535,
            cog=65535,
            satellites_visible=255,
            yaw=0,
        )
    )

    row = tc.create_row(
        msg, received_at_utc="2026-12-06T16:00:00+00:00", received_mono_ns=100
    )

    assert row["time_usec"] == epoch_us
    assert row["time_usec_domain"] == "unix_epoch_us"
    assert row["gps_fix_type"] == 1
    assert row["gps_position_valid"] is False
    # Raw coordinates remain preserved for diagnostics despite no-fix state
    assert row["gps_latitude_deg"] == 0.0
    assert row["gps_longitude_deg"] == 0.0
    assert row["gps_altitude_m"] == 0.0
    assert row["gps_hdop"] is None
    assert row["gps_vdop"] is None
    assert row["gps_velocity_mps"] is None
    assert row["gps_course_deg"] is None
    assert row["satellites_visible"] is None
    assert row["gps_yaw_deg"] is None


@pytest.mark.parametrize(
    "fix_type, expected_valid",
    [
        (mavlink2.GPS_FIX_TYPE_NO_GPS, False),
        (mavlink2.GPS_FIX_TYPE_NO_FIX, False),
        (mavlink2.GPS_FIX_TYPE_2D_FIX, True),
        (mavlink2.GPS_FIX_TYPE_3D_FIX, True),
        (mavlink2.GPS_FIX_TYPE_DGPS, True),
        (mavlink2.GPS_FIX_TYPE_RTK_FIXED, True),
    ],
)
def test_gps_position_valid_fix_types(fix_type, expected_valid):
    msg = _with_src(
        mavlink2.MAVLink_gps_raw_int_message(
            time_usec=1_000_000,
            fix_type=fix_type,
            lat=0,
            lon=0,
            alt=0,
            eph=100,
            epv=100,
            vel=0,
            cog=0,
            satellites_visible=0,
        )
    )
    row = tc.create_row(msg, received_at_utc="t0", received_mono_ns=1)
    assert row["gps_fix_type"] == fix_type
    assert row["gps_position_valid"] is expected_valid
    assert row["gps_latitude_deg"] == 0.0
    assert row["gps_longitude_deg"] == 0.0
    assert row["gps_altitude_m"] == 0.0


def test_gps_extended_accuracy_sentinels_and_valid_zeros():
    int32_min = -2147483648
    int32_max = 2147483647
    uint32_max = 4294967295

    max_bounds = _with_src(
        mavlink2.MAVLink_gps_raw_int_message(
            time_usec=2_000_000,
            fix_type=mavlink2.GPS_FIX_TYPE_3D_FIX,
            lat=473979714,
            lon=85461641,
            alt=488155,
            eph=70,
            epv=110,
            vel=0,
            cog=0,
            satellites_visible=10,
            alt_ellipsoid=int32_max,
            h_acc=uint32_max,
            v_acc=uint32_max,
            vel_acc=uint32_max,
            hdg_acc=0,
            yaw=0,
        )
    )
    max_row = tc.create_row(max_bounds, received_at_utc="t0", received_mono_ns=1)
    assert max_row["gps_alt_ellipsoid_m"] == pytest.approx(int32_max / 1000.0)
    assert max_row["gps_h_acc_m"] == pytest.approx(uint32_max / 1000.0)
    assert max_row["gps_v_acc_m"] == pytest.approx(uint32_max / 1000.0)
    assert max_row["gps_vel_acc_mps"] == pytest.approx(uint32_max / 1000.0)
    assert max_row["gps_velocity_mps"] == 0.0
    assert max_row["gps_course_deg"] == 0.0
    assert max_row["gps_yaw_deg"] is None

    min_bounds = _with_src(
        mavlink2.MAVLink_gps_raw_int_message(
            time_usec=2_000_001,
            fix_type=mavlink2.GPS_FIX_TYPE_3D_FIX,
            lat=0,
            lon=0,
            alt=0,
            eph=70,
            epv=110,
            vel=0,
            cog=0,
            satellites_visible=8,
            alt_ellipsoid=int32_min,
            h_acc=0,
            v_acc=0,
            vel_acc=0,
        )
    )
    min_row = tc.create_row(min_bounds, received_at_utc="t1", received_mono_ns=2)
    assert min_row["gps_alt_ellipsoid_m"] == pytest.approx(int32_min / 1000.0)
    assert min_row["gps_h_acc_m"] == 0.0
    assert min_row["gps_v_acc_m"] == 0.0
    assert min_row["gps_vel_acc_mps"] == 0.0

    valid_zeros = _with_src(
        mavlink2.MAVLink_gps_raw_int_message(
            time_usec=2_000_002,
            fix_type=mavlink2.GPS_FIX_TYPE_3D_FIX,
            lat=0,
            lon=0,
            alt=0,
            eph=100,
            epv=100,
            vel=0,
            cog=0,
            satellites_visible=8,
            alt_ellipsoid=0,
            h_acc=0,
            v_acc=0,
            vel_acc=0,
        )
    )
    zero_row = tc.create_row(valid_zeros, received_at_utc="t2", received_mono_ns=3)
    assert zero_row["gps_position_valid"] is True
    assert zero_row["gps_alt_ellipsoid_m"] == 0.0
    assert zero_row["gps_h_acc_m"] == 0.0
    assert zero_row["gps_v_acc_m"] == 0.0
    assert zero_row["gps_vel_acc_mps"] == 0.0
    assert zero_row["gps_velocity_mps"] == 0.0
    assert zero_row["gps_course_deg"] == 0.0


def test_mavlink2_forced_even_if_env_zero():
    env = dict(os.environ)
    env["MAVLINK20"] = "0"
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import os, telemetry_collector as tc; "
                "from pymavlink import mavutil; "
                "assert os.environ['MAVLINK20'] == '1'; "
                "assert mavutil.mavlink.WIRE_PROTOCOL_VERSION == '2.0'"
            ),
        ],
        cwd=tc.PROJECT_DIR,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.returncode == 0


def test_global_and_local_position_keep_distinct_fields():
    gpos = _with_src(
        mavlink2.MAVLink_global_position_int_message(
            time_boot_ms=2481180,
            lat=473979712,
            lon=85461637,
            alt=488215,
            relative_alt=-35,
            vx=125,
            vy=-50,
            vz=10,
            hdg=65535,
        )
    )
    lpos = _with_src(
        mavlink2.MAVLink_local_position_ned_message(
            time_boot_ms=2481212,
            x=1.5,
            y=-2.5,
            z=-10.0,
            vx=0.5,
            vy=-0.25,
            vz=0.1,
        )
    )

    gpos_row = tc.create_row(gpos, received_at_utc="t0", received_mono_ns=1)
    lpos_row = tc.create_row(lpos, received_at_utc="t1", received_mono_ns=2)

    assert gpos_row["gpos_latitude_deg"] == pytest.approx(47.3979712)
    assert gpos_row["gpos_relative_altitude_m"] == pytest.approx(-0.035)
    assert gpos_row["gpos_velocity_x_mps"] == pytest.approx(1.25)
    assert gpos_row["gpos_velocity_y_mps"] == pytest.approx(-0.5)
    assert gpos_row["gpos_velocity_z_mps"] == pytest.approx(0.1)
    assert gpos_row["gpos_heading_deg"] is None
    assert gpos_row["gps_latitude_deg"] is None
    assert gpos_row["local_velocity_x_mps"] is None

    assert lpos_row["local_velocity_x_mps"] == pytest.approx(0.5)
    assert lpos_row["local_velocity_y_mps"] == pytest.approx(-0.25)
    assert lpos_row["local_velocity_z_mps"] == pytest.approx(0.1)
    assert lpos_row["gpos_velocity_x_mps"] is None


def test_estimator_status_nan_handling_and_units():
    msg = _with_src(
        mavlink2.MAVLink_estimator_status_message(
            time_usec=2_500_000_000,
            flags=319,
            vel_ratio=0.12,
            pos_horiz_ratio=0.08,
            pos_vert_ratio=0.05,
            mag_ratio=0.03,
            hagl_ratio=float("nan"),
            tas_ratio=float("inf"),
            pos_horiz_accuracy=0.35,
            pos_vert_accuracy=0.65,
        )
    )

    row = tc.create_row(msg, received_at_utc="t0", received_mono_ns=10)

    assert row["time_usec"] == 2_500_000_000
    assert row["time_usec_domain"] == "boot_us"
    assert row["est_flags"] == 319
    assert row["est_vel_ratio"] == pytest.approx(0.12)
    assert row["est_hagl_ratio"] is None
    assert row["est_tas_ratio"] is None
    assert row["est_pos_horiz_accuracy_m"] == pytest.approx(0.35)
    assert row["est_pos_vert_accuracy_m"] == pytest.approx(0.65)


def test_sys_status_and_heartbeat_no_onboard_timestamps():
    sys_msg = _with_src(
        mavlink2.MAVLink_sys_status_message(
            onboard_control_sensors_present=0x8000003F,
            onboard_control_sensors_enabled=0x0000003F,
            onboard_control_sensors_health=0x0000003F,
            load=254,
            voltage_battery=65535,
            current_battery=-1,
            battery_remaining=-1,
            drop_rate_comm=15,
            errors_comm=2,
            errors_count1=0,
            errors_count2=0,
            errors_count3=0,
            errors_count4=0,
            onboard_control_sensors_present_extended=1,
            onboard_control_sensors_enabled_extended=1,
            onboard_control_sensors_health_extended=1,
        )
    )
    sys_row = tc.create_row(sys_msg, received_at_utc="t0", received_mono_ns=10)

    assert sys_row["time_usec"] is None
    assert sys_row["time_usec_domain"] is None
    assert sys_row["time_boot_ms"] is None
    assert sys_row["sys_cpu_load_pct"] == pytest.approx(25.4)
    assert sys_row["sys_battery_voltage_v"] is None
    assert sys_row["sys_battery_current_a"] is None
    assert sys_row["sys_battery_remaining_pct"] is None
    assert sys_row["sys_drop_rate_comm_pct"] == pytest.approx(0.15)
    assert sys_row["sys_sensors_present_extended"] == 1

    # PX4 AUTO (4) / LOITER (3) -> custom_mode = (3 << 24) | (4 << 16)
    hb_msg = _with_src(
        mavlink2.MAVLink_heartbeat_message(
            type=mavlink2.MAV_TYPE_QUADROTOR,
            autopilot=mavlink2.MAV_AUTOPILOT_PX4,
            base_mode=157,
            custom_mode=(3 << 24) | (4 << 16),
            system_status=mavlink2.MAV_STATE_STANDBY,
            mavlink_version=3,
        )
    )
    hb_row = tc.create_row(hb_msg, received_at_utc="t1", received_mono_ns=20)

    assert hb_row["time_usec"] is None
    assert hb_row["time_boot_ms"] is None
    assert hb_row["hb_px4_main_mode"] == 4
    assert hb_row["hb_px4_sub_mode"] == 3
    assert hb_row["hb_system_status"] == mavlink2.MAV_STATE_STANDBY


def test_highres_imu_fields_and_zero_time_usec():
    imu_msg = _with_src(
        mavlink2.MAVLink_highres_imu_message(
            time_usec=0,
            xacc=0.01,
            yacc=-0.02,
            zacc=-9.81,
            xgyro=0.001,
            ygyro=0.002,
            zgyro=-0.003,
            xmag=0.2,
            ymag=-0.1,
            zmag=0.4,
            abs_pressure=955.9,
            diff_pressure=0.0,
            pressure_alt=488.0,
            temperature=15.0,
            fields_updated=0x1FFF,
        )
    )
    row = tc.create_row(imu_msg, received_at_utc="t0", received_mono_ns=1)

    assert row["time_usec"] == 0
    assert row["time_usec_domain"] == "boot_us"
    assert row["mag_x_gauss"] == pytest.approx(0.2)
    assert row["diff_pressure_hpa"] == pytest.approx(0.0)
    assert row["pressure_alt_m"] == pytest.approx(488.0)
    assert row["imu_fields_updated"] == 0x1FFF


@pytest.mark.parametrize(
    "raw_usec, expected",
    [
        (None, (None, None)),
        (-1, (None, None)),
        (0, (0, "boot_us")),
        (1, (1, "boot_us")),
        (tc.UNIX_EPOCH_THRESHOLD_US - 1, (tc.UNIX_EPOCH_THRESHOLD_US - 1, "boot_us")),
        (tc.UNIX_EPOCH_THRESHOLD_US, (tc.UNIX_EPOCH_THRESHOLD_US, "unix_epoch_us")),
    ],
)
def test_classify_time_usec_domains(raw_usec, expected):
    assert tc.classify_time_usec(raw_usec) == expected


def test_zero_time_usec_preserved_across_usec_messages():
    gps_msg = _with_src(
        mavlink2.MAVLink_gps_raw_int_message(
            time_usec=0,
            fix_type=mavlink2.GPS_FIX_TYPE_NO_GPS,
            lat=0,
            lon=0,
            alt=0,
            eph=65535,
            epv=65535,
            vel=65535,
            cog=65535,
            satellites_visible=255,
        )
    )
    est_msg = _with_src(
        mavlink2.MAVLink_estimator_status_message(
            time_usec=0,
            flags=0,
            vel_ratio=0.0,
            pos_horiz_ratio=0.0,
            pos_vert_ratio=0.0,
            mag_ratio=0.0,
            hagl_ratio=0.0,
            tas_ratio=0.0,
            pos_horiz_accuracy=0.0,
            pos_vert_accuracy=0.0,
        )
    )

    gps_row = tc.create_row(gps_msg, received_at_utc="t0", received_mono_ns=1)
    est_row = tc.create_row(est_msg, received_at_utc="t1", received_mono_ns=2)

    assert gps_row["time_usec"] == 0
    assert gps_row["time_usec_domain"] == "boot_us"
    assert gps_row["gps_position_valid"] is False
    assert est_row["time_usec"] == 0
    assert est_row["time_usec_domain"] == "boot_us"


def test_output_file_protection(tmp_path, monkeypatch):
    baseline = Path(tc.PROJECT_DIR) / "data" / "telemetry.csv"

    with pytest.raises(ValueError, match="protected baseline"):
        tc.validate_output_path("data/telemetry.csv")

    with pytest.raises(ValueError, match="protected baseline"):
        tc.validate_output_path("./data/../data/telemetry.csv")

    # Protection still holds when invoked from a different working directory.
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ValueError, match="protected baseline"):
        tc.validate_output_path(str(baseline))

    # Protection holds through a symlink pointing to the baseline file.
    symlink_path = tmp_path / "telemetry_link.csv"
    try:
        symlink_path.symlink_to(baseline)
    except OSError:
        pass
    else:
        with pytest.raises(ValueError, match="protected baseline"):
            tc.validate_output_path(str(symlink_path))

    mismatched = tmp_path / "bad.csv"
    with open(mismatched, "w", newline="") as f:
        csv.writer(f).writerow(["wrong", "columns"])
    with pytest.raises(ValueError, match="does not match current schema"):
        tc.validate_output_path(str(mismatched))

    valid_new = tmp_path / "telemetry_v2.csv"
    tc.validate_output_path(str(valid_new))

    valid_existing = Path(valid_new)
    with open(valid_existing, "w", newline="") as f:
        csv.writer(f).writerow(tc.COLUMNS)
    tc.validate_output_path(str(valid_existing))


def _make_fake_connection(messages, close_error=None):
    class FakeConnection:
        WIRE_PROTOCOL_VERSION = "2.0"

        def __init__(self):
            self.close_calls = 0
            self._messages = iter(messages)

        def probably_vehicle_heartbeat(self, msg):
            return msg.autopilot != mavlink2.MAV_AUTOPILOT_INVALID

        def recv_match(self, type=None, blocking=True, timeout=1):
            item = next(self._messages, None)
            if isinstance(item, BaseException):
                raise item
            return item

        def close(self):
            self.close_calls += 1
            if close_error is not None:
                raise close_error

    return FakeConnection()


def test_connection_closed_when_no_vehicle_heartbeat(tmp_path, monkeypatch):
    fake_conn = _make_fake_connection([])
    monkeypatch.setattr(tc.mavutil, "mavlink_connection", lambda _conn: fake_conn)
    monkeypatch.setattr(tc, "wait_for_vehicle_heartbeat", lambda _conn, timeout=15.0: None)

    out_path = tmp_path / "no_hb.csv"
    tc.main(["--output", str(out_path)])

    assert fake_conn.close_calls == 1
    assert not out_path.exists()


def test_connection_closed_after_max_messages(tmp_path, monkeypatch):
    hb = _with_src(
        mavlink2.MAVLink_heartbeat_message(
            type=mavlink2.MAV_TYPE_QUADROTOR,
            autopilot=mavlink2.MAV_AUTOPILOT_PX4,
            base_mode=157,
            custom_mode=0,
            system_status=mavlink2.MAV_STATE_STANDBY,
            mavlink_version=3,
        )
    )
    att1 = _with_src(
        mavlink2.MAVLink_attitude_message(
            time_boot_ms=1000,
            roll=0.1,
            pitch=0.2,
            yaw=0.3,
            rollspeed=0.0,
            pitchspeed=0.0,
            yawspeed=0.0,
        )
    )
    att2 = _with_src(
        mavlink2.MAVLink_attitude_message(
            time_boot_ms=1010,
            roll=0.2,
            pitch=0.3,
            yaw=0.4,
            rollspeed=0.0,
            pitchspeed=0.0,
            yawspeed=0.0,
        )
    )
    fake_conn = _make_fake_connection([hb, att1, att2])
    monkeypatch.setattr(tc.mavutil, "mavlink_connection", lambda _conn: fake_conn)

    out_path = tmp_path / "max_msgs.csv"
    tc.main(["--output", str(out_path), "--max-messages", "2"])

    assert fake_conn.close_calls == 1
    with open(out_path, "r", newline="") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 2
    assert all(r["message_type"] == "ATTITUDE" for r in rows)


def test_connection_closed_on_collection_exception(tmp_path, monkeypatch):
    hb = _with_src(
        mavlink2.MAVLink_heartbeat_message(
            type=mavlink2.MAV_TYPE_QUADROTOR,
            autopilot=mavlink2.MAV_AUTOPILOT_PX4,
            base_mode=157,
            custom_mode=0,
            system_status=mavlink2.MAV_STATE_STANDBY,
            mavlink_version=3,
        )
    )
    fake_conn = _make_fake_connection(
        [hb, RuntimeError("recv failure")],
        close_error=OSError("close failure"),
    )
    monkeypatch.setattr(tc.mavutil, "mavlink_connection", lambda _conn: fake_conn)

    out_path = tmp_path / "err.csv"
    with pytest.raises(RuntimeError, match="recv failure"):
        tc.main(["--output", str(out_path)])

    assert fake_conn.close_calls == 1


def test_connection_closed_on_keyboard_interrupt(tmp_path, monkeypatch):
    hb = _with_src(
        mavlink2.MAVLink_heartbeat_message(
            type=mavlink2.MAV_TYPE_QUADROTOR,
            autopilot=mavlink2.MAV_AUTOPILOT_PX4,
            base_mode=157,
            custom_mode=0,
            system_status=mavlink2.MAV_STATE_STANDBY,
            mavlink_version=3,
        )
    )
    att1 = _with_src(
        mavlink2.MAVLink_attitude_message(
            time_boot_ms=1000,
            roll=0.1,
            pitch=0.2,
            yaw=0.3,
            rollspeed=0.0,
            pitchspeed=0.0,
            yawspeed=0.0,
        )
    )
    fake_conn = _make_fake_connection([hb, att1, KeyboardInterrupt()])
    monkeypatch.setattr(tc.mavutil, "mavlink_connection", lambda _conn: fake_conn)

    out_path = tmp_path / "ctrl_c.csv"
    tc.main(["--output", str(out_path)])

    assert fake_conn.close_calls == 1
    with open(out_path, "r", newline="") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 1
    assert rows[0]["message_type"] == "ATTITUDE"


def test_connection_closed_on_csv_write_exception(tmp_path, monkeypatch):
    hb = _with_src(
        mavlink2.MAVLink_heartbeat_message(
            type=mavlink2.MAV_TYPE_QUADROTOR,
            autopilot=mavlink2.MAV_AUTOPILOT_PX4,
            base_mode=157,
            custom_mode=0,
            system_status=mavlink2.MAV_STATE_STANDBY,
            mavlink_version=3,
        )
    )
    att1 = _with_src(
        mavlink2.MAVLink_attitude_message(
            time_boot_ms=1000,
            roll=0.1,
            pitch=0.2,
            yaw=0.3,
            rollspeed=0.0,
            pitchspeed=0.0,
            yawspeed=0.0,
        )
    )
    fake_conn = _make_fake_connection([hb, att1])
    monkeypatch.setattr(tc.mavutil, "mavlink_connection", lambda _conn: fake_conn)

    def fail_writerow(self, rowdict):
        raise OSError("disk full")

    monkeypatch.setattr(csv.DictWriter, "writerow", fail_writerow)

    out_path = tmp_path / "csv_err.csv"
    with pytest.raises(OSError, match="disk full"):
        tc.main(["--output", str(out_path)])

    assert fake_conn.close_calls == 1
