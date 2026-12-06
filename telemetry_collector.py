
import csv
import os
import time
from datetime import datetime, timezone

from pymavlink import mavutil

# PX4 SITL MAVLink connection
CONNECTION = "udpin:0.0.0.0:14540"
OUTPUT_FILE = "data/telemetry.csv"

MESSAGE_TYPES = [
    "GPS_RAW_INT",
    "GLOBAL_POSITION_INT",
    "ATTITUDE",
    "LOCAL_POSITION_NED",
    "HIGHRES_IMU",
]

COLUMNS = [
    "received_at_utc",
    "message_type",
    "time_usec",
    "time_boot_ms",
    "latitude_deg",
    "longitude_deg",
    "altitude_m",
    "relative_altitude_m",
    "gps_fix_type",
    "satellites_visible",
    "gps_eph_m",
    "gps_epv_m",
    "gps_velocity_mps",
    "gps_course_deg",
    "velocity_x_mps",
    "velocity_y_mps",
    "velocity_z_mps",
    "heading_deg",
    "roll_rad",
    "pitch_rad",
    "yaw_rad",
    "roll_speed_rad_s",
    "pitch_speed_rad_s",
    "yaw_speed_rad_s",
    "position_x_m",
    "position_y_m",
    "position_z_m",
    "accel_x_mps2",
    "accel_y_mps2",
    "accel_z_mps2",
    "gyro_x_rad_s",
    "gyro_y_rad_s",
    "gyro_z_rad_s",
    "mag_x",
    "mag_y",
    "mag_z",
    "pressure_hpa",
    "temperature_c",
]


def convert(value, divisor=1):
    if value is None:
        return None
    return value / divisor


def create_row(message):
    msg_type = message.get_type()

    row = {column: None for column in COLUMNS}
    row["received_at_utc"] = datetime.now(
        timezone.utc
    ).isoformat()
    row["message_type"] = msg_type

    if msg_type == "GPS_RAW_INT":
        row.update({
            "time_usec": message.time_usec,
            "latitude_deg": convert(message.lat, 1e7),
            "longitude_deg": convert(message.lon, 1e7),
            "altitude_m": convert(message.alt, 1000),
            "gps_fix_type": message.fix_type,
            "satellites_visible": message.satellites_visible,
            "gps_eph_m": convert(message.eph, 100),
            "gps_epv_m": convert(message.epv, 100),
            "gps_velocity_mps": convert(message.vel, 100),
            "gps_course_deg": convert(message.cog, 100),
        })

    elif msg_type == "GLOBAL_POSITION_INT":
        row.update({
            "time_boot_ms": message.time_boot_ms,
            "latitude_deg": convert(message.lat, 1e7),
            "longitude_deg": convert(message.lon, 1e7),
            "altitude_m": convert(message.alt, 1000),
            "relative_altitude_m": convert(
                message.relative_alt, 1000
            ),
            "velocity_x_mps": convert(message.vx, 100),
            "velocity_y_mps": convert(message.vy, 100),
            "velocity_z_mps": convert(message.vz, 100),
            "heading_deg": convert(message.hdg, 100)
            if message.hdg != 65535 else None,
        })

    elif msg_type == "ATTITUDE":
        row.update({
            "time_boot_ms": message.time_boot_ms,
            "roll_rad": message.roll,
            "pitch_rad": message.pitch,
            "yaw_rad": message.yaw,
            "roll_speed_rad_s": message.rollspeed,
            "pitch_speed_rad_s": message.pitchspeed,
            "yaw_speed_rad_s": message.yawspeed,
        })

    elif msg_type == "LOCAL_POSITION_NED":
        row.update({
            "time_boot_ms": message.time_boot_ms,
            "position_x_m": message.x,
            "position_y_m": message.y,
            "position_z_m": message.z,
            "velocity_x_mps": message.vx,
            "velocity_y_mps": message.vy,
            "velocity_z_mps": message.vz,
        })

    elif msg_type == "HIGHRES_IMU":
        row.update({
            "time_usec": message.time_usec,
            "accel_x_mps2": message.xacc,
            "accel_y_mps2": message.yacc,
            "accel_z_mps2": message.zacc,
            "gyro_x_rad_s": message.xgyro,
            "gyro_y_rad_s": message.ygyro,
            "gyro_z_rad_s": message.zgyro,
            "mag_x": message.xmag,
            "mag_y": message.ymag,
            "mag_z": message.zmag,
            "pressure_hpa": message.abs_pressure,
            "temperature_c": message.temperature,
        })

    return row


def main():
    os.makedirs("data", exist_ok=True)

    file_exists = (
        os.path.exists(OUTPUT_FILE)
        and os.path.getsize(OUTPUT_FILE) > 0
    )

    print("Connecting to PX4 SITL...")
    connection = mavutil.mavlink_connection(CONNECTION)

    heartbeat = connection.wait_heartbeat(timeout=15)

    if heartbeat is None:
        print("ERROR: No heartbeat received. Check PX4 SITL.")
        return

    print("Connected to PX4!")
    print("System ID:", connection.target_system)
    print("Collecting telemetry. Press Ctrl+C to stop.")
    print("Output:", OUTPUT_FILE)

    count = 0

    try:
        with open(OUTPUT_FILE, "a", newline="") as file:
            writer = csv.DictWriter(
                file, fieldnames=COLUMNS
            )

            if not file_exists:
                writer.writeheader()

            while True:
                message = connection.recv_match(
                    type=MESSAGE_TYPES,
                    blocking=True,
                    timeout=1
                )

                if message is None:
                    continue

                row = create_row(message)
                writer.writerow(row)
                file.flush()

                count += 1

                if count % 50 == 0:
                    print(
                        f"Collected {count} messages | "
                        f"Latest: {message.get_type()}"
                    )

    except KeyboardInterrupt:
        print("\nCollection stopped.")

    finally:
        print("Total messages collected:", count)
        print("Saved to:", OUTPUT_FILE)


if __name__ == "__main__":
    main()
