"""configuration.lrsx (EEPROM file system image, 4096 bytes) and config.EEPROM (text) as written by the analyzer.

configuration.lrsx node layout (persistent_data_file.h): uint8 id, uint8 size (32-bit words incl. the node header),
uint16 data/crc, followed by size-1 data words. A later node with the same id supersedes an earlier one.
Each node's CRC covers only its own id/size/data, so nodes can be dropped without touching the others.
"""
import struct

SIZE = 4096
MAG_MATRIX, EXT_MAG_MATRIX = 50, 51


def nodes(buf):
    i = 0
    while i + 4 <= len(buf):
        nid, size, data = struct.unpack_from('<BBH', buf, i)
        if (nid == 0xff and size == 0xff) or size == 0:
            break
        yield i, nid, size, data, buf[i:i + 4 * size]
        i += 4 * size


def drop(path, out, ids):
    """copy configuration.lrsx without the given ids (e.g. the compass matrices 50, 51)"""
    buf = open(path, 'rb').read()
    keep = b''.join(raw for off, nid, size, data, raw in nodes(buf) if nid not in ids)
    with open(out, 'wb') as f:
        f.write(keep + b'\xff' * (SIZE - len(keep)))


def has_ids(path):
    return {nid for off, nid, size, data, raw in nodes(open(path, 'rb').read())}


def read_text_config(path):
    """config.EEPROM (analyzer output): 'name = value' lines -> dict of floats (angles in degrees)"""
    out = {}
    for line in open(path):
        k, _, v = line.partition('=')
        try:
            out[k.strip()] = float(v)
        except ValueError:
            pass
    return out
