"""Sensor mounting orientation (SensTilt roll / pitch / yaw) in the lib convention.

R(roll, pitch, yaw) is the rotation matrix of quaternion<>::from_euler (3-2-1 Euler angles, degrees).
It maps sensor -> airframe for the mounting angles and airframe (body) -> NED for the attitude.

If the airframe attitude computed with the mounting angles M is off by small angles (d_roll, d_pitch, d_yaw)
(computed minus true), the corrected mounting is R(d_roll, d_pitch, d_yaw) @ R(M).
"""
import numpy as np


def R(roll, pitch, yaw):
    """rotation matrix of the Euler angles (degrees), same as quaternion<>::from_euler + get_rotation_matrix"""
    r, p, y = np.radians([roll, pitch, yaw]) / 2
    e0 = np.cos(r) * np.cos(p) * np.cos(y) + np.sin(r) * np.sin(p) * np.sin(y)
    e1 = np.sin(r) * np.cos(p) * np.cos(y) - np.cos(r) * np.sin(p) * np.sin(y)
    e2 = np.cos(r) * np.sin(p) * np.cos(y) + np.sin(r) * np.cos(p) * np.sin(y)
    e3 = np.cos(r) * np.cos(p) * np.sin(y) - np.sin(r) * np.sin(p) * np.cos(y)
    return np.array([[2 * (e0 * e0 + e1 * e1) - 1, 2 * (e1 * e2 - e0 * e3), 2 * (e1 * e3 + e0 * e2)],
                     [2 * (e1 * e2 + e0 * e3), 2 * (e0 * e0 + e2 * e2) - 1, 2 * (e2 * e3 - e0 * e1)],
                     [2 * (e1 * e3 - e0 * e2), 2 * (e2 * e3 + e0 * e1), 2 * (e0 * e0 + e3 * e3) - 1]])


def euler(M):
    """inverse of R: (roll, pitch, yaw) in degrees"""
    return (float(np.degrees(np.arctan2(M[2, 1], M[2, 2]))),
            float(np.degrees(-np.arcsin(np.clip(M[2, 0], -1, 1)))),
            float(np.degrees(np.arctan2(M[1, 0], M[0, 0]))))


def corrected(mount, d_roll=0.0, d_pitch=0.0, d_yaw=0.0):
    """mounting angles after removing the attitude error (d_roll, d_pitch, d_yaw) = computed - true, degrees"""
    return euler(R(d_roll, d_pitch, d_yaw) @ R(*mount))


def body_from_ned(vec_ned, roll, pitch, yaw):
    """rotate NED vectors (n x 3) into the body frame with the attitude (degrees, arrays of length n)"""
    r, p, y = np.radians(roll), np.radians(pitch), np.radians(yaw)
    cr, sr, cp, sp, cy, sy = np.cos(r), np.sin(r), np.cos(p), np.sin(p), np.cos(y), np.sin(y)
    # rows of R^T = columns of R (body axes in NED)
    x = np.stack([cp * cy, cp * sy, -sp], axis=1)
    yb = np.stack([sr * sp * cy - cr * sy, sr * sp * sy + cr * cy, sr * cp], axis=1)
    z = np.stack([cr * sp * cy + sr * sy, cr * sp * sy - sr * cy, cr * cp], axis=1)
    return np.stack([np.sum(x * vec_ned, axis=1), np.sum(yb * vec_ned, axis=1), np.sum(z * vec_ned, axis=1)], axis=1)


if __name__ == '__main__':
    for m in [(-92.076, -0.836, -1.3), (-180, 0, 0), (0, 0, 0), (7.89, -0.194, -90.085)]:
        assert np.allclose(R(*euler(R(*m))), R(*m))
    att = np.array([[10.0, 5.0, 30.0]])
    v = np.array([[1.0, 2.0, 3.0]])
    assert np.allclose(body_from_ned(v, *att.T)[0], R(*att[0]).T @ v[0])
    print('orientation self test ok')
