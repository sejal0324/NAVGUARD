
import argparse
import csv
import math
import os
import time
from datetime import datetime, timezone

# Force MAVLink 2.0 before importing mavutil so extension fields
# (e.g. GPS_RAW_INT.h_acc/v_acc/yaw, SYS_STATUS.*_extended) are always parsed,
# overriding any pre-existing MAVLINK20=0 in the environment.
os.environ["MAVLINK20"] = "1"

from pymavlink import mavutil

# PX4 SITL MAVLink connection (port 14540 streams in PX4 onboard mode)
CONNECTION = "udpin:0.0.0.0:14540"
OUTPUT_FILE = "data/telemetry_v2.csv"
PROJECT_DIR = os.path.dirname(os.path.realpath(__file__))
PROTECTED_BASELINE_FILE = os.path.realpath(
    os.path.join(PROJECT_DIR, "data", "telemetry.csv")
)

# MAVLink time_usec >= 1e15 (~2001-09-09 UTC) indicates UNIX epoch microseconds;
# smaller positive values indicate microseconds since system boot.
UNIX_EPOCH_THRESHOLD_US = 1_000_000_000_000_000
FLUSH_EVERY_N = 50

# PX4 streams ESTIMATOR_STATUS (common.xml, id=230) rather than ArduPilot's
# EKF_STATUS_REPORT (ardupilotmega.xml, id=193), which is not supported by PX4.
MESSAGE_TYPES = [
    "HEARTBEAT",
    "SYS_STATUS",
    "GPS_RAW_INT",
    "GLOBAL_POSITION_INT",
    "ATTITUDE",
    "LOCAL_POSITION_NED",
    "HIGHRES_IMU",
    "ESTIMATOR_STATUS",
]

COLUMNS = [
    "received_at_utc",
    "received_mono_ns",
    "message_type",
    "src_system",
    "src_component",
    "time_usec",
    "time_usec_domain",
    "time_boot_ms",
    # GPS_RAW_INT (raw GNSS)
    "gps_latitude_deg",
    "gps_longitude_deg",
    "gps_altitude_m",
    "gps_alt_ellipsoid_m",
    "gps_fix_type",
    # Raw MAVLink fix-presence flag: True when fix_type >= GPS_FIX_TYPE_2D_FIX (2);
    # False for NO_GPS (0) / NO_FIX (1). This does NOT imply 3D navigation usability
    # (fix_type >= 3), GPS sensor health, or PX4 EKF2 GNSS fusion acceptance.
    # Raw coordinates remain preserved even when gps_position_valid is False.
    "gps_position_valid",
    "satellites_visible",
    "gps_hdop",
    "gps_vdop",
    "gps_h_acc_m",
    "gps_v_acc_m",
    "gps_vel_acc_mps",
    "gps_velocity_mps",
    "gps_course_deg",
    "gps_yaw_deg",
    # GLOBAL_POSITION_INT (fused global estimate)
    "gpos_latitude_deg",
    "gpos_longitude_deg",
    "gpos_altitude_m",
    "gpos_relative_altitude_m",
    "gpos_velocity_x_mps",
    "gpos_velocity_y_mps",
    "gpos_velocity_z_mps",
    "gpos_heading_deg",
    # ATTITUDE
    "roll_rad",
    "pitch_rad",
    "yaw_rad",
    "roll_speed_rad_s",
    "pitch_speed_rad_s",
    "yaw_speed_rad_s",
    # LOCAL_POSITION_NED
    "position_x_m",
    "position_y_m",
    "position_z_m",
    "local_velocity_x_mps",
    "local_velocity_y_mps",
    "local_velocity_z_mps",
    # HIGHRES_IMU
    "accel_x_mps2",
    "accel_y_mps2",
    "accel_z_mps2",
    "gyro_x_rad_s",
    "gyro_y_rad_s",
    "gyro_z_rad_s",
    "mag_x_gauss",
    "mag_y_gauss",
    "mag_z_gauss",
    "abs_pressure_hpa",
    "diff_pressure_hpa",
    "pressure_alt_m",
    "temperature_c",
    "imu_fields_updated",
    # HEARTBEAT
    "hb_type",
    "hb_autopilot",
    "hb_base_mode",
    "hb_custom_mode",
    "hb_px4_main_mode",
    "hb_px4_sub_mode",
    "hb_system_status",
    "hb_mavlink_version",
    # ESTIMATOR_STATUS
    "est_flags",
    "est_vel_ratio",
    "est_pos_horiz_ratio",
    "est_pos_vert_ratio",
    "est_mag_ratio",
    "est_hagl_ratio",
    "est_tas_ratio",
    "est_pos_horiz_accuracy_m",
    "est_pos_vert_accuracy_m",
    # SYS_STATUS
    "sys_sensors_present",
    "sys_sensors_enabled",
    "sys_sensors_health",
    "sys_sensors_present_extended",
    "sys_sensors_enabled_extended",
    "sys_sensors_health_extended",
    "sys_cpu_load_pct",
    "sys_battery_voltage_v",
    "sys_battery_current_a",
    "sys_battery_remaining_pct",
    "sys_drop_rate_comm_pct",
    "sys_errors_comm",
]

UINT8_MAX = 255
UINT16_MAX = 65535
MAV_AUTOPILOT_PX4 = mavutil.mavlink.MAV_AUTOPILOT_PX4
GPS_FIX_TYPE_2D_FIX = mavutil.mavlink.GPS_FIX_TYPE_2D_FIX


def is_gps_position_valid(fix_type):
    """Return True if raw MAVLink fix_type >= GPS_FIX_TYPE_2D_FIX (2).

    MAVLink GPS_FIX_TYPE values:
      0 = NO_GPS, 1 = NO_FIX -> False (zero-initialized coords are not valid fixes)
      2 = 2D_FIX -> True here solely as raw fix presence for schema/field applicability
                    (NOT sufficient for 3D navigation usability or PX4 EKF2 fusion)
      3 = 3D_FIX, 4..8 = DGPS/RTK/STATIC/PPP -> True (3D or better fix)
    """
    return fix_type is not None and fix_type >= GPS_FIX_TYPE_2D_FIX


def clean_value(value, invalid_values=()):
    """Return value if valid and finite, else None."""
    if value is None:
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if value in invalid_values:
        return None
    return value


def convert(value, divisor=1, invalid_values=()):
    """Scale a MAVLink numeric field after filtering sentinel and non-finite values."""
    cleaned = clean_value(value, invalid_values=invalid_values)
    if cleaned is None:
        return None
    return cleaned / divisor


def classify_time_usec(time_usec):
    """Return (time_usec, domain) preserving integer clock domain without mixing clocks.

    Preserves 0 as a valid boot-clock timestamp (uint64_t time_usec has no
    invalid sentinel in common.xml).
    """
    if time_usec is None or time_usec < 0:
        return None, None
    domain = (
        "unix_epoch_us"
        if time_usec >= UNIX_EPOCH_THRESHOLD_US
        else "boot_us"
    )
    return int(time_usec), domain


def validate_output_path(output_path):
    """Refuse to overwrite or append to the baseline dataset or mismatched CSV schemas."""
    resolved = os.path.realpath(output_path)
    if resolved == PROTECTED_BASELINE_FILE:
        raise ValueError(
            f"Refusing to write to protected baseline file: {output_path}"
        )

    if os.path.exists(output_path) and os.path.getsize(output_path) > 0:
        with open(output_path, "r", newline="") as existing:
            reader = csv.reader(existing)
            header = next(reader, None)
        if header != COLUMNS:
            raise ValueError(
                f"Existing CSV header in {output_path} does not match current schema."
            )


def create_row(message, received_at_utc=None, received_mono_ns=None):
    """Map a parsed pymavlink message into a schema-aligned CSV row dictionary."""
    msg_type = message.get_type()

    row = {column: None for column in COLUMNS}
    row["received_at_utc"] = (
        received_at_utc
        if received_at_utc is not None
        else datetime.now(timezone.utc).isoformat()
    )
    row["received_mono_ns"] = (
        received_mono_ns
        if received_mono_ns is not None
        else time.monotonic_ns()
    )
    row["message_type"] = msg_type
    row["src_system"] = (
        message.get_srcSystem() if hasattr(message, "get_srcSystem") else None
    )
    row["src_component"] = (
        message.get_srcComponent() if hasattr(message, "get_srcComponent") else None
    )

    if msg_type == "GPS_RAW_INT":
        time_usec, domain = classify_time_usec(message.time_usec)
        fix_type = clean_value(message.fix_type)
        # common.xml defines no invalid sentinel for alt_ellipsoid, h_acc, v_acc,
        # or vel_acc; preserve received values (including 0 and type boundaries).
        row.update({
            "time_usec": time_usec,
            "time_usec_domain": domain,
            "gps_latitude_deg": convert(message.lat, 1e7),
            "gps_longitude_deg": convert(message.lon, 1e7),
            "gps_altitude_m": convert(message.alt, 1000.0),
            "gps_alt_ellipsoid_m": convert(
                getattr(message, "alt_ellipsoid", None), 1000.0
            ),
            "gps_fix_type": fix_type,
            "gps_position_valid": is_gps_position_valid(fix_type),
            "satellites_visible": clean_value(
                message.satellites_visible, invalid_values=(UINT8_MAX,)
            ),
            "gps_hdop": convert(
                message.eph, 100.0, invalid_values=(UINT16_MAX,)
            ),
            "gps_vdop": convert(
                message.epv, 100.0, invalid_values=(UINT16_MAX,)
            ),
            "gps_h_acc_m": convert(getattr(message, "h_acc", None), 1000.0),
            "gps_v_acc_m": convert(getattr(message, "v_acc", None), 1000.0),
            "gps_vel_acc_mps": convert(getattr(message, "vel_acc", None), 1000.0),
            "gps_velocity_mps": convert(
                message.vel, 100.0, invalid_values=(UINT16_MAX,)
            ),
            "gps_course_deg": convert(
                message.cog, 100.0, invalid_values=(UINT16_MAX,)
            ),
            "gps_yaw_deg": convert(
                getattr(message, "yaw", None),
                100.0,
                invalid_values=(0, UINT16_MAX),
            ),
        })

    elif msg_type == "GLOBAL_POSITION_INT":
        row.update({
            "time_boot_ms": clean_value(message.time_boot_ms),
            "gpos_latitude_deg": convert(message.lat, 1e7),
            "gpos_longitude_deg": convert(message.lon, 1e7),
            "gpos_altitude_m": convert(message.alt, 1000.0),
            "gpos_relative_altitude_m": convert(message.relative_alt, 1000.0),
            "gpos_velocity_x_mps": convert(message.vx, 100.0),
            "gpos_velocity_y_mps": convert(message.vy, 100.0),
            "gpos_velocity_z_mps": convert(message.vz, 100.0),
            "gpos_heading_deg": convert(
                message.hdg, 100.0, invalid_values=(UINT16_MAX,)
            ),
        })

    elif msg_type == "ATTITUDE":
        row.update({
            "time_boot_ms": clean_value(message.time_boot_ms),
            "roll_rad": clean_value(message.roll),
            "pitch_rad": clean_value(message.pitch),
            "yaw_rad": clean_value(message.yaw),
            "roll_speed_rad_s": clean_value(message.rollspeed),
            "pitch_speed_rad_s": clean_value(message.pitchspeed),
            "yaw_speed_rad_s": clean_value(message.yawspeed),
        })

    elif msg_type == "LOCAL_POSITION_NED":
        row.update({
            "time_boot_ms": clean_value(message.time_boot_ms),
            "position_x_m": clean_value(message.x),
            "position_y_m": clean_value(message.y),
            "position_z_m": clean_value(message.z),
            "local_velocity_x_mps": clean_value(message.vx),
            "local_velocity_y_mps": clean_value(message.vy),
            "local_velocity_z_mps": clean_value(message.vz),
        })

    elif msg_type == "HIGHRES_IMU":
        time_usec, domain = classify_time_usec(message.time_usec)
        row.update({
            "time_usec": time_usec,
            "time_usec_domain": domain,
            "accel_x_mps2": clean_value(message.xacc),
            "accel_y_mps2": clean_value(message.yacc),
            "accel_z_mps2": clean_value(message.zacc),
            "gyro_x_rad_s": clean_value(message.xgyro),
            "gyro_y_rad_s": clean_value(message.ygyro),
            "gyro_z_rad_s": clean_value(message.zgyro),
            "mag_x_gauss": clean_value(message.xmag),
            "mag_y_gauss": clean_value(message.ymag),
            "mag_z_gauss": clean_value(message.zmag),
            "abs_pressure_hpa": clean_value(message.abs_pressure),
            "diff_pressure_hpa": clean_value(message.diff_pressure),
            "pressure_alt_m": clean_value(message.pressure_alt),
            "temperature_c": clean_value(message.temperature),
            "imu_fields_updated": clean_value(message.fields_updated),
        })

    elif msg_type == "HEARTBEAT":
        is_px4 = message.autopilot == MAV_AUTOPILOT_PX4
        custom_mode = clean_value(message.custom_mode)
        row.update({
            "hb_type": clean_value(message.type),
            "hb_autopilot": clean_value(message.autopilot),
            "hb_base_mode": clean_value(message.base_mode),
            "hb_custom_mode": custom_mode,
            "hb_px4_main_mode": (
                (custom_mode >> 16) & 0xFF
                if is_px4 and custom_mode is not None
                else None
            ),
            "hb_px4_sub_mode": (
                (custom_mode >> 24) & 0xFF
                if is_px4 and custom_mode is not None
                else None
            ),
            "hb_system_status": clean_value(message.system_status),
            "hb_mavlink_version": clean_value(message.mavlink_version),
        })

    elif msg_type == "ESTIMATOR_STATUS":
        time_usec, domain = classify_time_usec(message.time_usec)
        row.update({
            "time_usec": time_usec,
            "time_usec_domain": domain,
            "est_flags": clean_value(message.flags),
            "est_vel_ratio": clean_value(message.vel_ratio),
            "est_pos_horiz_ratio": clean_value(message.pos_horiz_ratio),
            "est_pos_vert_ratio": clean_value(message.pos_vert_ratio),
            "est_mag_ratio": clean_value(message.mag_ratio),
            "est_hagl_ratio": clean_value(message.hagl_ratio),
            "est_tas_ratio": clean_value(message.tas_ratio),
            "est_pos_horiz_accuracy_m": clean_value(message.pos_horiz_accuracy),
            "est_pos_vert_accuracy_m": clean_value(message.pos_vert_accuracy),
        })

    elif msg_type == "SYS_STATUS":
        row.update({
            "sys_sensors_present": clean_value(
                message.onboard_control_sensors_present
            ),
            "sys_sensors_enabled": clean_value(
                message.onboard_control_sensors_enabled
            ),
            "sys_sensors_health": clean_value(
                message.onboard_control_sensors_health
            ),
            "sys_sensors_present_extended": clean_value(
                getattr(message, "onboard_control_sensors_present_extended", None)
            ),
            "sys_sensors_enabled_extended": clean_value(
                getattr(message, "onboard_control_sensors_enabled_extended", None)
            ),
            "sys_sensors_health_extended": clean_value(
                getattr(message, "onboard_control_sensors_health_extended", None)
            ),
            "sys_cpu_load_pct": convert(message.load, 10.0),
            "sys_battery_voltage_v": convert(
                message.voltage_battery, 1000.0, invalid_values=(UINT16_MAX,)
            ),
            "sys_battery_current_a": convert(
                message.current_battery, 100.0, invalid_values=(-1,)
            ),
            "sys_battery_remaining_pct": clean_value(
                message.battery_remaining, invalid_values=(-1,)
            ),
            "sys_drop_rate_comm_pct": convert(message.drop_rate_comm, 100.0),
            "sys_errors_comm": clean_value(message.errors_comm),
        })

    return row


def wait_for_vehicle_heartbeat(connection, timeout=15.0):
    """Wait for a heartbeat originating from an autopilot rather than GCS/peripherals."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        remaining = max(0.1, deadline - time.monotonic())
        msg = connection.recv_match(
            type="HEARTBEAT", blocking=True, timeout=min(1.0, remaining)
        )
        if msg is not None and connection.probably_vehicle_heartbeat(msg):
            return msg
    return None


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="Collect MAVLink telemetry from PX4 SITL into a CSV log."
    )
    parser.add_argument(
        "--connection",
        default=CONNECTION,
        help=f"pymavlink connection string (default: {CONNECTION})",
    )
    parser.add_argument(
        "--output",
        default=OUTPUT_FILE,
        help=f"Output CSV file path (default: {OUTPUT_FILE})",
    )
    parser.add_argument(
        "--max-messages",
        type=int,
        default=None,
        help="Optional stop limit on number of messages collected.",
    )
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    output_dir = os.path.dirname(args.output)
    if output_dir:
        os.makedirs(output_dir, exist_ok=True)

    validate_output_path(args.output)
    file_exists = (
        os.path.exists(args.output)
        and os.path.getsize(args.output) > 0
    )

    print("Connecting to PX4 SITL...")
    connection = mavutil.mavlink_connection(args.connection)
    try:
        count = 0
        heartbeat = None
        heartbeat = wait_for_vehicle_heartbeat(connection, timeout=15.0)
        if heartbeat is None:
            print("ERROR: No vehicle heartbeat received. Check PX4 SITL.")
            return

        target_system = heartbeat.get_srcSystem()
        print("Connected to PX4!")
        print("System ID:", target_system)
        print("MAVLink wire protocol:", connection.WIRE_PROTOCOL_VERSION)
        print("Collecting telemetry. Press Ctrl+C to stop.")
        print("Output:", args.output)

        with open(args.output, "a", newline="") as file:
            writer = csv.DictWriter(file, fieldnames=COLUMNS)

            if not file_exists:
                writer.writeheader()

            while True:
                if (
                    args.max_messages is not None
                    and count >= args.max_messages
                ):
                    break

                message = connection.recv_match(
                    type=MESSAGE_TYPES,
                    blocking=True,
                    timeout=1,
                )
                if message is None:
                    continue

                received_at_utc = datetime.now(timezone.utc).isoformat()
                received_mono_ns = time.monotonic_ns()

                if message.get_srcSystem() != target_system:
                    continue
                if (
                    message.get_type() == "HEARTBEAT"
                    and not connection.probably_vehicle_heartbeat(message)
                ):
                    continue

                row = create_row(
                    message,
                    received_at_utc=received_at_utc,
                    received_mono_ns=received_mono_ns,
                )
                writer.writerow(row)
                count += 1

                if count % FLUSH_EVERY_N == 0:
                    file.flush()
                    print(
                        f"Collected {count} messages | "
                        f"Latest: {message.get_type()}"
                    )

            file.flush()

    except KeyboardInterrupt:
        print("\nCollection stopped.")

    finally:
        try:
            connection.close()
        except Exception as close_err:
            print(f"WARNING: Failed to close MAVLink connection: {close_err}")
        if heartbeat is not None:
            print("Total messages collected:", count)
            print("Saved to:", args.output)


if __name__ == "__main__":
    main()
