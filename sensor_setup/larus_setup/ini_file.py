"""larus_sensor_config.ini: the file the sensor reads from the SD card root at boot (read_configuration_file.cpp).

Only the mnemonics of the firmware's PERSISTENT_DATA table are accepted (lib Persistent_Data/persistent_data.cpp),
one value per line, angles in degrees, plain decimal numbers (my_atof: no exponent).
The firmware reads at most 1022 bytes: a longer file is ignored completely (ASCII_file_reader, BUFLEN 1024).
The compass calibration matrices cannot be set this way.
"""
import struct

MAX_BYTES = 1000    # firmware limit 1022 bytes, with a margin

# section, mnemonic, format; the order of the template sw_sensor/configuration/larus_sensor_config.ini
LAYOUT = [
    ('sensor-orientation', [('SensTilt_Roll', '%.3f'), ('SensTilt_Pitch', '%.3f'), ('SensTilt_Yaw', '%.3f')]),
    ('pressure-calibration', [('Pitot_Offset', '%.0f'), ('Pitot_Span', '%.4f'), ('QNH-delta', '%.1f')]),
    ('preferences', [('Mag_Auto_Calib', '%.0f'), ('Vario_TC', '%.1f'), ('Vario_Int_TC', '%.0f'), ('Wind_TC', '%.0f'),
                     ('Mean_Wind_TC', '%.0f'), ('Vario_P_TC', '%.1f'), ('GGA_RMC_off', '%.0f')]),
    ('GNSS-type', [('GNSS_CONFIG', '%.1f')]),
    ('D-GNSS-configuration', [('ANT_BASELEN', '%.3f'), ('ANT_SLAVE_DOWN', '%.3f'), ('ANT_SLAVE_RIGHT', '%.3f')]),
]


def horizon_date(value):
    """HorizBlockUntil is stored as (year << 16) + (month << 8) + day in the bits of a float"""
    u = struct.unpack('<I', struct.pack('<f', value))[0]
    y, m, d = u >> 16, (u >> 8) & 0xff, u & 0xff
    if 2000 <= y <= 2100 and 1 <= m <= 12 and 1 <= d <= 31:
        return '%04d-%02d-%02d' % (y, m, d)
    return None


def write_ini(path, values, header_lines):
    """values: mnemonic -> float (ini units). Parameters without a value are left out (the sensor keeps its own)."""
    text = ''.join('; %s\n' % line for line in header_lines)
    for section, entries in LAYOUT:
        lines = ['%s = %s' % (k, fmt % values[k]) for k, fmt in entries if values.get(k) is not None]
        if lines:
            text += '\n[%s]\n' % section + '\n'.join(lines) + '\n'
    h = values.get('HorizBlockUntil')
    date = horizon_date(h) if h is not None else None
    if date:
        text += '\n[AHRS]\nHorizBlockUntil = %s\n' % date
    if len(text.encode()) > MAX_BYTES:
        raise ValueError('ini file too long for the firmware: %d bytes > %d' % (len(text.encode()), MAX_BYTES))
    with open(path, 'w', newline='\n') as f:
        f.write(text)
    return len(text.encode())
