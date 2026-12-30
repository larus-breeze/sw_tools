/***********************************************************************//**
 * @file		sensor_data_analyzer.cpp
 * @brief		converter: legacy *.f37 flight log (+ *.EEPROM) -> *.lrsx in the current flexible file format
 * @author		Dr. Klaus Schaefer
 * @copyright 		Copyright 2021 Dr. Klaus Schaefer. All rights reserved.
 * @license 		This project is released under the GNU Public License GPL-3.0

    <Larus Flight Sensor Firmware>

    This program is free software: you can redistribute it and/or modify
    it under the terms of the GNU General Public License as published by
    the Free Software Foundation, either version 3 of the License, or
    (at your option) any later version.

    This program is distributed in the hope that it will be useful,
    but WITHOUT ANY WARRANTY; without even the implied warranty of
    MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
    GNU General Public License for more details.

    You should have received a copy of the GNU General Public License
    along with this program.  If not, see <http://www.gnu.org/licenses/>.

 **************************************************************************/


#include <iostream>
#include <fstream>
#include "stdio.h"
#include "stdlib.h"
#include "string.h"
#include "system_configuration.h"
#include "persistent_data_file_emulation.h"
#include "data_structures.h"
#include "persistent_data.h"
#include "persistent_data_file.h"
#include "EEPROM_emulation.h"
#include "system_state.h"
#include "flexible_log_file_implementation.h"
#include "compass_calibrator_3D.h"
#include "mutex_implementation.h"
#include "NAV_tuning_parameters.h"
#include <fenv.h>
#include <math.h>
#include <vector>
#include <algorithm>

// The converted file looks like one written by the current firmware (FLEXIBLE_LOG_FILE_FORMAT_VERSION 2):
// FILE_FORMAT_VERSION, LARUS_DESCRIPTION (from the *.EEPROM text), EEPROM_FILE, SENSOR_STATUS,
// then per 10 ms sample IMU_DATA, PRESSURE_DATA, SUPPLEMENTARY_DATA and per GNSS epoch GNSS_ACC + (D_)GNSS_DATA.
// The *.f37 data carry no time stamps: the IMU and pressure records get a local 10 ms clock.
//
// *.f50 (firmware 2022, e.g. 0.0.1-63): the same plus a low-cost IMU, a second absolute pressure sensor and
// ambient air data (WITH_DENSITY_DATA). Only the fields of the *.f37 layout are converted.

#pragma pack(push, 1)
//! measurement data of the *.f50 format
typedef struct
{
  float3vector acc;		//!< XSENSE MTi1 IMU
  float3vector gyro;
  float3vector mag;
  float3vector lowcost_acc;
  float3vector lowcost_gyro;
  float3vector lowcost_mag;
  float pitot_pressure;
  float static_pressure;
  float absolute_pressure;	//!< second MS5611 on the PCB
  float static_sensor_temperature;
  float absolute_sensor_temperature;
  float supply_voltage;
  float outside_air_temperature;
  float outside_air_humidity;	//!< 0.0 .. 1.0
} measurement_data_f50_t;

//! one 10 ms sample of the *.f50 format
typedef struct
{
  measurement_data_f50_t m;
  legacy_coordinates_t c;
} observations_f50_t;
#pragma pack(pop)

static_assert( sizeof( legacy_observations_type) == 37 * sizeof( float), "*.f37 record size");
static_assert( sizeof( observations_f50_t) == 50 * sizeof( float), "*.f50 record size");

//! *.f50 sample -> *.f37 layout
static void f50_to_f37( const observations_f50_t &in, legacy_observations_type &out)
{
  out.m.acc = in.m.acc;
  out.m.gyro = in.m.gyro;
  out.m.mag = in.m.mag;
  out.m.pitot_pressure = in.m.pitot_pressure;
  out.m.static_pressure = in.m.static_pressure;
  out.m.static_sensor_temperature = in.m.static_sensor_temperature;
  out.m.supply_voltage = in.m.supply_voltage;
  out.c = in.c;
}

//! sample i of the raw *.f37 / *.f50 data in the *.f37 layout
static void get_sample( const char *in_data, unsigned i, bool f50_format, legacy_observations_type &sample)
{
  if( f50_format)
    {
      observations_f50_t f50_sample;
      memcpy( (void *)&f50_sample, in_data + (size_t)i * sizeof( observations_f50_t), sizeof( f50_sample));
      f50_to_f37( f50_sample, sample);
    }
  else
    memcpy( (void *)&sample, in_data + (size_t)i * sizeof( legacy_observations_type), sizeof( sample));
}

#define SAMPLES_PER_SECOND		100	//!< the IMU samples are 10 ms apart
#define TRIM_MARGIN_S			180	//!< data kept before the takeoff and after the landing / s
#define AIRBORNE_CONFIRMATION_S		10	//!< the airborne condition must hold this long
#define GROUND_STOP_S			30	//!< standing still this long separates two flights
#define GROUND_STOP_SPEED		3.0f	//!< ground speed / m/s below which the aircraft stands still
#define PITOT_AIRBORNE_PA		60.0f	//!< dynamic pressure / Pa above which the aircraft flies (IAS ~ 10 m/s)
#define PITOT_GROUND_PA			30.0f	//!< dynamic pressure / Pa below which the aircraft stands still (IAS ~ 7 m/s)
#define PITOT_USABLE_EPOCHS		150	//!< the pitot is used if it showed flight in this many GNSS epochs

//! finite float test on the bit pattern: std::isfinite() may compile to an ordered comparison,
//! which raises FE_INVALID on a NaN (floating point exceptions are enabled)
static bool is_finite( float x)
{
  uint32_t bits;
  memcpy( &bits, &x, sizeof( bits));
  return ( bits & 0x7f800000) != 0x7f800000;
}

static bool is_finite( double x)
{
  uint64_t bits;
  memcpy( &bits, &x, sizeof( bits));
  return ( bits & 0x7ff0000000000000ull) != 0x7ff0000000000000ull;
}

// Prototype data logger formats (2019 / 2020), float32 words without time stamps at 200 Hz, early forms of the
// *.f37 record. Sat count, fix type and nano are not filled, the vertical velocity is a climb rate (up).
// The files contain framing slips (a few words missing or extra) and may end with a partial record, so the
// records are re-synchronized by plausibility (pressures, IMU, date, coordinates). Two 5 ms samples are averaged
// into one 10 ms sample of the *.f37 layout.
//
// *.BIN (2019): 27 words: IMU, pitot, static, GNSS position, velocity, latitude, longitude, date, track, ground speed
// *.FLG (2020): 31 words: the same plus the D-GNSS baseline as a unit vector (NED) and its heading (radians)

#pragma pack(push, 1)
//! one 5 ms sample of the *.BIN format (2019)
typedef struct
{
  float3vector acc;		//!< XSENSE MTi1 IMU
  float3vector gyro;
  float3vector mag;
  float pitot_pressure;
  float static_pressure;
  float3vector position;	//!< NED / m
  float3vector speed;		//!< north, east / m/s, then UP (not down) / m/s
  double latitude;
  double longitude;
  uint8_t year, month, day, hour, minute, second;
  uint8_t SATS_number;		//!< not filled (0)
  uint8_t sat_fix_type;		//!< not filled (0)
  float heading_motion;		//!< ground track / degrees
  float speed_motion;		//!< ground speed / m/s
  int16_t geo_sep_dm;
  uint16_t dummy;
  uint32_t unused;		//!< 0
} observations_bin2019_t;

//! one 5 ms sample of the *.FLG format (2020)
typedef struct
{
  float3vector acc;		//!< XSENSE MTi1 IMU
  float3vector gyro;
  float3vector mag;
  float pitot_pressure;
  float static_pressure;
  float3vector position;	//!< NED / m
  float3vector speed;		//!< north, east / m/s, then UP (not down) / m/s
  float heading_motion;		//!< ground track / degrees
  float speed_motion;		//!< ground speed / m/s
  float3vector relPosNED;	//!< D-GNSS baseline primary -> secondary antenna, UNIT vector, 0 = no D-GNSS
  float relPosHeading;		//!< D-GNSS baseline azimuth / radians, 0 .. 2 pi
  float unknown[2];		//!< always 1.0, 0.0
  double latitude;
  double longitude;
  uint8_t year, month, day, hour, minute, second;
  int16_t geo_sep_dm;
} observations_flg2020_t;
#pragma pack(pop)

static_assert( sizeof( observations_bin2019_t) == 27 * sizeof( float), "*.BIN record size");
static_assert( sizeof( observations_flg2020_t) == 31 * sizeof( float), "*.FLG record size");

//! the content of both prototype formats
typedef struct
{
  float3vector acc, gyro, mag;
  float pitot_pressure, static_pressure;
  float3vector position, speed;		//!< speed NED (DOWN already negated)
  float heading_motion, speed_motion;
  double latitude, longitude;
  uint8_t date_time[6];			//!< year (2 digits), month, day, hour, minute, second
  int16_t geo_sep_dm;
  bool D_GNSS;				//!< baseline valid
  float3vector relPosNED;
  float relPosHeading;
} prototype_sample_t;

static bool in_range( float x, float low, float high)
{
  return is_finite( x) && x >= low && x <= high;
}

static bool plausible_vector( const float3vector &v, float limit)
{
  return in_range( v[0], -limit, limit) && in_range( v[1], -limit, limit) && in_range( v[2], -limit, limit);
}

//! re-synchronization test, common part
static bool plausible_prototype( const prototype_sample_t &s)
{
  const uint8_t *t = s.date_time;
  return in_range( s.static_pressure, 30000.0f, 110000.0f)
      && in_range( s.pitot_pressure, -2000.0f, 10000.0f)
      && plausible_vector( s.acc, 200.0f)
      && plausible_vector( s.gyro, 40.0f)
      && plausible_vector( s.mag, 100.0f)
      && t[1] >= 1 && t[1] <= 12 && t[2] >= 1 && t[2] <= 31 && t[3] < 24 && t[4] < 60 && t[5] < 60
      && is_finite( s.latitude) && is_finite( s.longitude)
      && fabs( s.latitude) <= 90.0 && fabs( s.longitude) <= 180.0;
}

//! decode one *.BIN record, false if not plausible
static bool decode_bin2019( const uint32_t *words, prototype_sample_t &p)
{
  observations_bin2019_t s;
  memcpy( (void *)&s, words, sizeof( s));
  memset( (void *)&p, 0, sizeof( p));
  p.acc = s.acc;
  p.gyro = s.gyro;
  p.mag = s.mag;
  p.pitot_pressure = s.pitot_pressure;
  p.static_pressure = s.static_pressure;
  p.position = s.position;
  p.speed = s.speed;
  p.heading_motion = s.heading_motion;
  p.speed_motion = s.speed_motion;
  p.latitude = s.latitude;
  p.longitude = s.longitude;
  memcpy( p.date_time, &s.year, sizeof( p.date_time));
  p.geo_sep_dm = s.geo_sep_dm;
  if( not plausible_prototype( p))
    return false;
  if( is_finite( p.speed[DOWN]))
    p.speed[DOWN] = -p.speed[DOWN]; // logged as climb rate
  return true;
}

//! decode one *.FLG record, false if not plausible
static bool decode_flg2020( const uint32_t *words, prototype_sample_t &p)
{
  observations_flg2020_t s;
  memcpy( (void *)&s, words, sizeof( s));
  memset( (void *)&p, 0, sizeof( p));
  p.acc = s.acc;
  p.gyro = s.gyro;
  p.mag = s.mag;
  p.pitot_pressure = s.pitot_pressure;
  p.static_pressure = s.static_pressure;
  p.position = s.position;
  p.speed = s.speed;
  p.heading_motion = s.heading_motion;
  p.speed_motion = s.speed_motion;
  p.latitude = s.latitude;
  p.longitude = s.longitude;
  memcpy( p.date_time, &s.year, sizeof( p.date_time));
  p.geo_sep_dm = s.geo_sep_dm;
  if( not plausible_prototype( p) || not plausible_vector( s.relPosNED, 2.0f))
    return false;
  if( is_finite( p.speed[DOWN]))
    p.speed[DOWN] = -p.speed[DOWN]; // logged as climb rate
  float length2 = SQR( s.relPosNED[0]) + SQR( s.relPosNED[1]) + SQR( s.relPosNED[2]);
  p.D_GNSS = length2 > 0.81f && length2 < 1.21f && in_range( s.relPosHeading, -7.0f, 7.0f);
  if( p.D_GNSS)
    {
      p.relPosNED = s.relPosNED;
      p.relPosHeading = s.relPosHeading;
    }
  return true;
}

static float3vector mean( const float3vector &a, const float3vector &b)
{
  float3vector m;
  for( unsigned i = 0; i < 3; ++i)
    m[i] = 0.5f * ( a[i] + b[i]);
  return m;
}

//! prototype data (*.BIN, *.FLG) -> *.f37 samples: re-synchronize, average two 5 ms samples, mark the GNSS epochs
//! A new GNSS epoch (10 Hz) is a change of position or velocity; nano (not logged) is made up from the
//! number of the epoch within the second. Fix: position and velocity plausible (sat fix type not logged),
//! D-GNSS (*.FLG): a unit baseline vector.
static void convert_prototype( const uint32_t *words, size_t size_words, bool flg_format,
			       std::vector <legacy_observations_type> &out)
{
  const char *name = flg_format ? "*.FLG (2020)" : "*.BIN (2019)";
  const size_t record_words = flg_format ? sizeof( observations_flg2020_t) / sizeof( uint32_t)
					 : sizeof( observations_bin2019_t) / sizeof( uint32_t);
  bool (*decode)( const uint32_t *, prototype_sample_t &) = flg_format ? decode_flg2020 : decode_bin2019;

  std::vector <prototype_sample_t> samples;
  samples.reserve( size_words / record_words);
  size_t skipped_words = 0, resyncs = 0;
  bool in_sync = false;
  prototype_sample_t s, next;
  for( size_t p = 0; p + record_words <= size_words; )
    {
      bool accept = decode( words + p, s)
	  && ( in_sync || ( p + 2 * record_words <= size_words && decode( words + p + record_words, next)));
      if( not accept)
	{
	  if( in_sync)
	    ++resyncs;
	  in_sync = false;
	  ++skipped_words;
	  ++p;
	  continue;
	}
      in_sync = true;
      samples.push_back( s);
      p += record_words;
    }
  printf ("%s: %u samples at 200 Hz, %u re-synchronizations, %u words skipped\n",
	  name, (unsigned)samples.size(), (unsigned)resyncs, (unsigned)skipped_words);

  out.clear();
  out.reserve( samples.size() / 2);
  int32_t nano = -1; // of the last epoch
  unsigned epoch_in_second = 0;
  uint8_t epoch_second = 0xff;
  unsigned epochs = 0, fixes = 0, headings = 0;
  for( size_t i = 0; i + 1 < samples.size(); i += 2)
    {
      const prototype_sample_t &a = samples[i], &b = samples[i + 1];
      legacy_observations_type o;
      memset( (void *)&o, 0, sizeof( o));
      o.m.acc = mean( a.acc, b.acc);
      o.m.gyro = mean( a.gyro, b.gyro);
      o.m.mag = mean( a.mag, b.mag);
      o.m.pitot_pressure = 0.5f * ( a.pitot_pressure + b.pitot_pressure);
      o.m.static_pressure = 0.5f * ( a.static_pressure + b.static_pressure);
      // no sensor temperature and supply voltage: 0

      legacy_coordinates_t &c = o.c;
      c.position = b.position;
      c.speed = b.speed;
      c.heading_motion = b.heading_motion;
      c.speed_motion = b.speed_motion;
      c.latitude = b.latitude;
      c.longitude = b.longitude;
      memcpy( &c.year, b.date_time, sizeof( b.date_time));
      c.geo_sep_dm = b.geo_sep_dm;
      bool fix = plausible_vector( b.position, 1e6f) && plausible_vector( b.speed, 150.0f)
	  && ( b.latitude != 0.0 || b.longitude != 0.0);
      c.sat_fix_type = fix ? SAT_FIX : SAT_FIX_NONE;
      if( fix && b.D_GNSS)
	{
	  c.sat_fix_type |= SAT_HEADING;
	  c.relPosNED = b.relPosNED;
	  c.relPosHeading = b.relPosHeading;
	}

      // new epoch: position or velocity changed within the pair or since the last pair
      const prototype_sample_t &before = i > 0 ? samples[i - 1] : a;
      bool new_epoch = i == 0
	  || memcmp( (const void *)&b.position, (const void *)&before.position, sizeof( float3vector)) != 0
	  || memcmp( (const void *)&b.speed, (const void *)&before.speed, sizeof( float3vector)) != 0;
      if( new_epoch)
	{
	  if( b.date_time[5] != epoch_second)
	    {
	      epoch_second = b.date_time[5];
	      epoch_in_second = 0;
	    }
	  else if( epoch_in_second < 9)
	    ++epoch_in_second;
	  int32_t new_nano = (int32_t)epoch_in_second * 100000000;
	  if( new_nano == nano) // the converter detects an epoch by a change of nano
	    ++new_nano;
	  nano = new_nano;
	  ++epochs;
	  if( fix)
	    ++fixes;
	  if( c.sat_fix_type & SAT_HEADING)
	    ++headings;
	}
      c.nano = nano;
      out.push_back( o);
    }
  printf ("%s: %u samples at 100 Hz, %u GNSS epochs (%u with fix, %u with D-GNSS heading)\n",
	  name, (unsigned)out.size(), epochs, fixes, headings);
}

// Logger formats 2021 / early 2022 (firmware 0.0.1-xx), float32 words at 100 Hz without time stamps.
// The file extension is the number of words per record. All records begin with the 24-word measurement record
// (MTi IMU, low-cost IMU, pitot, static, second absolute pressure, two temperatures, supply voltage),
// followed by the GNSS coordinates:
// *.f46: coordinates of 22 words (no speed accuracy, sat count, fix type, nano)
// *.f94, *.f99: the *.f46 record followed by 48 / 53 words of algorithm output (ignored)
// *.f48: coordinates of 24 words in the layout of legacy_coordinates_t (2021: sat count and fix type not filled)
// The vertical GNSS velocity was logged as climb rate (up) until May 2022: the sign is checked per file.
// SD card write errors drop or repeat 4 KB blocks, so the records are re-synchronized by plausibility.

#pragma pack(push, 1)
//! measurement data of the 2021 formats (= the first 24 words of *.f50)
typedef struct
{
  float3vector acc;		//!< XSENSE MTi1 IMU
  float3vector gyro;
  float3vector mag;
  float3vector lowcost_acc;
  float3vector lowcost_gyro;
  float3vector lowcost_mag;
  float pitot_pressure;
  float static_pressure;
  float absolute_pressure;	//!< second MS5611 on the PCB
  float static_sensor_temperature;
  float absolute_sensor_temperature;
  float supply_voltage;
} measurement_data_2021_t;

//! GNSS coordinates of the *.f46 format (and the beginning of *.f94, *.f99)
typedef struct
{
  float3vector position;	//!< NED / m
  float3vector speed;		//!< north, east, vertical / m/s
  float3vector acceleration;	//!< NED / m/s^2
  float heading_motion;		//!< ground track / degrees
  float speed_motion;		//!< ground speed / m/s
  float3vector relPosNED;	//!< D-GNSS baseline as unit vector
  float relPosHeading;		//!< D-GNSS baseline azimuth / radians
  uint32_t padding;		//!< alignment of the doubles
  double latitude;
  double longitude;
  uint8_t year, month, day, hour, minute, second;
  int16_t geo_sep_dm;
} coordinates_f46_t;
#pragma pack(pop)

static_assert( sizeof( measurement_data_2021_t) == 24 * sizeof( float), "2021 measurement record size");
static_assert( sizeof( coordinates_f46_t) == 22 * sizeof( float), "*.f46 coordinates size");
static_assert( sizeof( legacy_coordinates_t) == 24 * sizeof( float), "*.f48 coordinates size");

//! record words of a 2021 format given by the file extension, 0 if none
static unsigned format_2021_words( const char *extension)
{
  static const unsigned words[] = { 46, 48, 94, 99 };
  for( unsigned w : words)
    {
      char name[8];
      sprintf( name, ".f%u", w);
      if( strcmp( extension, name) == 0)
	return w;
    }
  return 0;
}

//! decode one record of a 2021 format, false if not plausible
static bool decode_2021( const uint32_t *words, unsigned record_words, legacy_observations_type &o)
{
  measurement_data_2021_t m;
  memcpy( (void *)&m, words, sizeof( m));
  memset( (void *)&o, 0, sizeof( o));
  o.m.acc = m.acc;
  o.m.gyro = m.gyro;
  o.m.mag = m.mag;
  o.m.pitot_pressure = m.pitot_pressure;
  o.m.static_pressure = m.static_pressure;
  o.m.static_sensor_temperature = m.static_sensor_temperature;
  o.m.supply_voltage = m.supply_voltage;

  legacy_coordinates_t &c = o.c;
  const uint32_t *coordinates = words + sizeof( m) / sizeof( uint32_t);
  if( record_words == 48)
    memcpy( (void *)&c, coordinates, sizeof( c));
  else
    {
      coordinates_f46_t s;
      memcpy( (void *)&s, coordinates, sizeof( s));
      c.position = s.position;
      c.speed = s.speed;
      c.acceleration = s.acceleration;
      c.heading_motion = s.heading_motion;
      c.speed_motion = s.speed_motion;
      c.relPosNED = s.relPosNED;
      c.relPosHeading = s.relPosHeading;
      c.latitude = s.latitude;
      c.longitude = s.longitude;
      memcpy( &c.year, &s.year, 6);
      c.geo_sep_dm = s.geo_sep_dm;
    }

  bool no_date = c.year == 0 && c.month == 0 && c.day == 0;
  return in_range( m.static_pressure, 30000.0f, 110000.0f)
      && in_range( m.pitot_pressure, -2000.0f, 10000.0f)
      && in_range( m.static_sensor_temperature, -50.0f, 100.0f)
      && in_range( m.supply_voltage, 0.0f, 40.0f)
      && plausible_vector( m.acc, 200.0f)
      && plausible_vector( m.gyro, 40.0f)
      && plausible_vector( m.mag, 100.0f)
      && plausible_vector( m.lowcost_gyro, 40.0f)
      && ( no_date || ( c.year >= 20 && c.year <= 23 && c.month >= 1 && c.month <= 12 && c.day >= 1 && c.day <= 31
			&& c.hour < 24 && c.minute < 60 && c.second < 60))
      && is_finite( c.latitude) && is_finite( c.longitude)
      && fabs( c.latitude) <= 90.0 && fabs( c.longitude) <= 180.0;
}

//! 2021 formats -> *.f37 samples: re-synchronize, check the vertical velocity sign, set fix type and GNSS epochs
//! A new GNSS epoch is a change of position or velocity. *.f48 since 2022 carries nano, sat count and fix type,
//! else nano is made up from the number of the epoch within the second and the fix from plausible coordinates.
//! D-GNSS: a unit baseline vector.
static void convert_2021( const uint32_t *words, size_t size_words, unsigned record_words,
			  std::vector <legacy_observations_type> &out)
{
  out.clear();
  out.reserve( size_words / record_words);
  size_t skipped_words = 0, resyncs = 0;
  bool in_sync = false;
  legacy_observations_type s, next;
  for( size_t p = 0; p + record_words <= size_words; )
    {
      bool accept = decode_2021( words + p, record_words, s)
	  && ( in_sync || ( p + 2 * record_words <= size_words && decode_2021( words + p + record_words, record_words, next)));
      if( not accept)
	{
	  if( in_sync)
	    ++resyncs;
	  in_sync = false;
	  ++skipped_words;
	  ++p;
	  continue;
	}
      in_sync = true;
      out.push_back( s);
      p += record_words;
    }
  printf ("*.f%u (2021): %u samples at 100 Hz, %u re-synchronizations, %u words skipped\n",
	  record_words, (unsigned)out.size(), (unsigned)resyncs, (unsigned)skipped_words);

  // fix type logged? (*.f48 since 2022)
  bool logged_fix = false;
  if( record_words == 48)
    for( const legacy_observations_type &o : out)
      if( o.c.sat_fix_type != 0 || o.c.SATS_number != 0)
	{
	  logged_fix = true;
	  break;
	}

  // vertical velocity: down (as today) or climb rate? Compare with the change of the down position.
  double correlation = 0.0;
  for( size_t i = 100; i + 100 < out.size(); i += 100)
    {
      const legacy_coordinates_t &a = out[i - 100].c, &b = out[i].c, &f = out[i + 100].c;
      float d = f.position[DOWN] - a.position[DOWN];
      if( is_finite( d) && fabs( d) < 200.0f && is_finite( b.speed[DOWN]))
	correlation += d * b.speed[DOWN];
    }
  bool climb_rate = correlation < 0.0;
  printf ("*.f%u (2021): vertical GNSS velocity logged as %s, fix type %s\n", record_words,
	  climb_rate ? "climb rate (negated)" : "down", logged_fix ? "logged" : "from the coordinates");

  int32_t nano = -1; // of the last epoch
  unsigned epoch_in_second = 0;
  uint8_t epoch_second = 0xff;
  unsigned epochs = 0, fixes = 0, headings = 0;
  for( size_t i = 0; i < out.size(); ++i)
    {
      legacy_coordinates_t &c = out[i].c;
      const legacy_coordinates_t &before = out[i > 0 ? i - 1 : 0].c; // not yet modified: sign changes below only
      bool new_epoch = i == 0
	  || memcmp( (const void *)&c.position, (const void *)&before.position, sizeof( float3vector)) != 0
	  || memcmp( (const void *)&c.speed, (const void *)&before.speed, sizeof( float3vector)) != 0;
      bool fix = plausible_vector( c.position, 1e6f) && plausible_vector( c.speed, 150.0f)
	  && ( c.latitude != 0.0 || c.longitude != 0.0);
      if( logged_fix) // 2022-02-22 .. 2022-03-10 the u-blox fix type (3 = 3D) was logged here
	fix = fix && ( c.sat_fix_type & SAT_FIX);
      float length2 = SQR( c.relPosNED[0]) + SQR( c.relPosNED[1]) + SQR( c.relPosNED[2]);
      bool heading = fix && plausible_vector( c.relPosNED, 2.0f) && length2 > 0.81f && length2 < 1.21f
	  && in_range( c.relPosHeading, -7.0f, 7.0f);
      c.sat_fix_type = ( fix ? SAT_FIX : SAT_FIX_NONE) | ( heading ? SAT_HEADING : 0);
      if( not logged_fix)
	{
	  if( new_epoch)
	    {
	      if( c.second != epoch_second)
		{
		  epoch_second = c.second;
		  epoch_in_second = 0;
		}
	      else if( epoch_in_second < 9)
		++epoch_in_second;
	      int32_t new_nano = (int32_t)epoch_in_second * 100000000;
	      if( new_nano == nano) // the converter detects an epoch by a change of nano
		++new_nano;
	      nano = new_nano;
	    }
	  c.nano = nano;
	}
      if( new_epoch)
	{
	  ++epochs;
	  if( c.sat_fix_type & SAT_FIX)
	    ++fixes;
	  if( c.sat_fix_type & SAT_HEADING)
	    ++headings;
	}
    }
  if( climb_rate)
    for( legacy_observations_type &o : out)
      if( is_finite( o.c.speed[DOWN]))
	o.c.speed[DOWN] = -o.c.speed[DOWN];
  printf ("*.f%u (2021): %u GNSS epochs (%u with fix, %u with D-GNSS heading)\n",
	  record_words, epochs, fixes, headings);
}

//! one output file: samples [first, end), takeoff and landing sample (both 0 if no flight)
typedef struct
{
  unsigned first, end, takeoff, landing;
  uint8_t takeoff_time[6]; //!< year (2 digits), month, day, hour, minute, second
} flight_window_t;

//! find the flights in the log
//! airborne: GNSS ground speed above AIRBORNE_TRIGGER_SPEED with a sat fix and (if the pitot works) the
//! dynamic pressure above PITOT_AIRBORNE_PA for AIRBORNE_CONFIRMATION_S (not when a trailer moves the sensor).
//! Two flights are separated by a ground stop: GROUND_STOP_S below GROUND_STOP_SPEED and PITOT_GROUND_PA
//! (not when the glider hovers in wave or ridge lift).
class flight_finder_t
{
public:
  //! feed one GNSS epoch
  //! @param sample index of the current IMU sample
  //! @param dynamic_pressure pitot pressure of the current sample / Pa
  //! @param date_time year (2 digits), month, day, hour, minute, second
  void on_GNSS( unsigned sample, uint8_t sat_fix_type, float v_north, float v_east, float dynamic_pressure,
		const uint8_t *date_time)
  {
    epoch_t e;
    e.sample = sample;
    // some logs contain garbage data: test before computing (floating point exceptions are enabled)
    e.valid = ( sat_fix_type & SAT_FIX) && is_finite( v_north) && is_finite( v_east)
	&& fabsf( v_north) < 1000.0f && fabsf( v_east) < 1000.0f;
    e.ground_speed = e.valid ? sqrtf( v_north * v_north + v_east * v_east) : 0.0f;
    e.dynamic_pressure = is_finite( dynamic_pressure) && fabsf( dynamic_pressure) < 1e5f ? dynamic_pressure : 0.0f;
    memcpy( e.date_time, date_time, sizeof( e.date_time));
    epochs.push_back( e);
  }

  //! the output files: one per flight, one with all data if there is no flight or keep_all is set
  std::vector <flight_window_t> get_windows( unsigned samples, bool keep_all) const
  {
    std::vector <flight_window_t> flights;
    flight_window_t all = { 0, samples, 0, 0, { 0}};
    if( keep_all)
      {
	printf ("all data kept\n");
	flights.push_back( all);
	return flights;
      }

    unsigned pitot_airborne = 0;
    for( const epoch_t &e : epochs)
      if( e.valid && e.ground_speed > AIRBORNE_TRIGGER_SPEED && e.dynamic_pressure > PITOT_AIRBORNE_PA)
	++pitot_airborne;
    const bool use_pitot = pitot_airborne >= PITOT_USABLE_EPOCHS;
    printf ( use_pitot ? "flight detection: ground speed and pitot pressure\n"
		       : "flight detection: ground speed only (pitot pressure not usable)\n");

    bool fast = false, slow = false, ground_stop = true;
    unsigned fast_since = 0, slow_since = 0;
    const uint8_t *fast_since_time = 0;
    for( const epoch_t &e : epochs)
      {
	bool is_fast = e.valid && e.ground_speed > AIRBORNE_TRIGGER_SPEED
	    && ( not use_pitot || e.dynamic_pressure > PITOT_AIRBORNE_PA);
	bool is_slow = e.valid && e.ground_speed < GROUND_STOP_SPEED
	    && ( not use_pitot || e.dynamic_pressure < PITOT_GROUND_PA);

	if( not is_slow)
	  slow = false;
	else if( not slow)
	  {
	    slow = true;
	    slow_since = e.sample;
	  }
	else if( e.sample - slow_since >= GROUND_STOP_S * SAMPLES_PER_SECOND)
	  ground_stop = true;

	if( not is_fast)
	  {
	    fast = false;
	    continue;
	  }
	if( not fast)
	  {
	    fast = true;
	    fast_since = e.sample;
	    fast_since_time = e.date_time;
	  }
	if( e.sample - fast_since < AIRBORNE_CONFIRMATION_S * SAMPLES_PER_SECOND)
	  continue;
	if( ground_stop) // a new flight
	  {
	    flight_window_t f = { 0, 0, fast_since, e.sample, { 0}};
	    memcpy( f.takeoff_time, fast_since_time, sizeof( f.takeoff_time));
	    flights.push_back( f);
	    ground_stop = false;
	  }
	flights.back().landing = e.sample;
      }

    if( flights.empty())
      {
	printf ("no flight found: all data kept\n");
	flights.push_back( all);
	return flights;
      }

    // margins, but not into the neighbour flights
    const unsigned margin = TRIM_MARGIN_S * SAMPLES_PER_SECOND;
    for( unsigned i = 0; i < flights.size(); ++i)
      {
	flight_window_t &f = flights[i];
	f.first = f.takeoff > margin ? f.takeoff - margin : 0;
	if( i > 0)
	  f.first = std::max( f.first, ( flights[i - 1].landing + f.takeoff) / 2);
	f.end = samples - f.landing > margin ? f.landing + margin : samples;
	if( i + 1 < flights.size())
	  f.end = std::min( f.end, ( f.landing + flights[i + 1].takeoff) / 2);
	printf ("flight %u of %u: takeoff at %.1f s, landing at %.1f s: keeping %.1f s .. %.1f s of %.1f s\n",
		i + 1, (unsigned)flights.size(),
		(double)f.takeoff / SAMPLES_PER_SECOND, (double)f.landing / SAMPLES_PER_SECOND,
		(double)f.first / SAMPLES_PER_SECOND, (double)f.end / SAMPLES_PER_SECOND,
		(double)samples / SAMPLES_PER_SECOND);
	printf ("flight %u of %u: takeoff UTC 20%02u-%02u-%02u %02u:%02u:%02u, flight time %.1f min\n",
		i + 1, (unsigned)flights.size(),
		f.takeoff_time[0], f.takeoff_time[1], f.takeoff_time[2], f.takeoff_time[3], f.takeoff_time[4], f.takeoff_time[5],
		(double)( f.landing - f.takeoff) / SAMPLES_PER_SECOND / 60.0);
      }
    return flights;
  }

private:
  typedef struct
  {
    unsigned sample;
    bool valid;
    float ground_speed;
    float dynamic_pressure;
    uint8_t date_time[6];
  } epoch_t;
  std::vector <epoch_t> epochs;
};

//! output path: base + suffix + ".lrsx", with "_<n>" if the log contains several flights
static void output_path( char *path, const char *base_path, const char *suffix, unsigned flight, unsigned flights)
{
  if( flights > 1)
    sprintf( path, "%s%s_%u.lrsx", base_path, suffix, flight + 1);
  else
    sprintf( path, "%s%s.lrsx", base_path, suffix);
}

//! find the flights in *.f37 / *.f50 data
static void find_flight( const char *in_data, unsigned records, bool f50_format, flight_finder_t &finder)
{
  int32_t nano = 0;
  legacy_observations_type sample;
  for( unsigned i = 0; i < records; ++i)
    {
      get_sample( in_data, i, f50_format, sample);
      const legacy_coordinates_t &l = sample.c;
      if( l.nano == nano) // no new GNSS epoch
	continue;
      nano = l.nano;
      finder.on_GNSS( i, l.sat_fix_type, l.speed[NORTH], l.speed[EAST], sample.m.pitot_pressure, &l.year);
    }
}

#define FLEX_BUF_SIZE 2048

uint32_t flex_buffer[FLEX_BUF_SIZE];
flexible_log_file_implementation_t flex_file (flex_buffer, FLEX_BUF_SIZE);

bool write_block( uint32_t * begin, uint32_t size_words)
{
  return flex_file.write_block( begin, size_words);
}

extern EEPROM_file_system <LOWEST_UNUSED_EEPROM_ID> permanent_data_file;

// referenced by the lib, not used here
Mutex_Wrapper_Type my_mutex;
void signal_logger_event( unsigned) {}
magnetic_calculation_data_t temporary_mag_calculation_data;
compass_calibrator_3D_t compass_calibrator_3D( temporary_mag_calculation_data);
compass_calibrator_3D_t external_compass_calibrator_3D( temporary_mag_calculation_data);
void trigger_compass_calibrator_3D_calculation( bool) {}
uint32_t UNIQUE_ID[4]={ 0x4711, 0, 0, 0};
uint32_t system_state;

using namespace std;

static void append( flexible_log_file_record_type type, const void *data, unsigned size_words)
{
  flex_file.append_record( type, (uint32_t *)data, size_words, flexible_log_file_t::FLEXIBLE_LOG_FILE_FORMAT_VERSION);
}

template <typename t> static void append( flexible_log_file_record_type type, const t &data)
{
  static_assert( sizeof( t) % sizeof( uint32_t) == 0, "record size must be a multiple of 4 bytes");
  append( type, &data, sizeof( t) / sizeof( uint32_t));
}

//! LARUS_DESCRIPTION record layout, as written by the firmware (communicator.cpp)
typedef struct
{
  char firmware[32];		//!< GIT_TAG_INFO, zero terminated
  uint32_t hardware_id[4];	//!< UNIQUE_ID[0..3]
  uint8_t flash_SHA256[32];	//!< SHA256 digest of the flash program
} larus_description_t;

static bool hex_bytes( const char *text, uint8_t *bytes, unsigned n)
{
  for( unsigned i = 0; i < n; ++i)
    {
      char pair[3] = { text[2 * i], text[2 * i + 1], 0};
      char *end;
      bytes[i] = (uint8_t)strtoul( pair, &end, 16);
      if( end != pair + 2)
	return false;
    }
  return true;
}

static void strip_line_end( char *line)
{
  char *p = line + strlen( line);
  while( p > line && ( p[-1] == '\n' || p[-1] == '\r' || p[-1] == ' '))
    *--p = 0;
}

//! read firmware version, hardware ID and flash SHA256 from the *.EEPROM text the firmware wrote with the log.
//! Firmware 2022 wrote a header without keys: line 1 GIT_TAG_INFO, line 2 UNIQUE_ID[0] as 8 hex digits.
static bool read_larus_description( const char *EEPROM_path, larus_description_t &d)
{
  memset( &d, 0, sizeof( d));
  FILE *fp = fopen( EEPROM_path, "r");
  if( fp == 0)
    return false;

  bool have_firmware = false, have_hardware = false;
  bool old_header = false;
  unsigned line_number = 0;
  char line[200];
  unsigned SHA_lines_expected = 0;
  while( fgets( line, sizeof( line), fp))
    {
      strip_line_end( line);
      ++line_number;
      if( line_number == 1 && line[0] != 0 && strchr( line, '=') == 0)
	{
	  const char *tag = line;
	  if( strncmp( tag, "-e ", 3) == 0) // some builds wrote the "echo -e" option into GIT_TAG_INFO
	    tag += 3;
	  strncpy( d.firmware, tag, sizeof( d.firmware) - 1);
	  have_firmware = old_header = true;
	}
      else if( line_number == 2 && old_header && strlen( line) == 8)
	{
	  char *end;
	  d.hardware_id[0] = (uint32_t)strtoul( line, &end, 16);
	  have_hardware = ( end == line + 8);
	}
      else if( SHA_lines_expected > 0) // two lines with 16 hex bytes each
	{
	  if( strlen( line) != 32 || not hex_bytes( line, d.flash_SHA256 + 16 * ( 2 - SHA_lines_expected), 16))
	    {
	      printf( "%s: bad SHA256 line \"%s\"\n", EEPROM_path, line);
	      memset( d.flash_SHA256, 0, sizeof( d.flash_SHA256));
	      SHA_lines_expected = 0;
	    }
	  else
	    --SHA_lines_expected;
	}
      else if( strncmp( line, "SHA256(Flash Program)", 21) == 0)
	SHA_lines_expected = 2;
      else if( strncmp( line, "Fw = ", 5) == 0)
	{
	  strncpy( d.firmware, line + 5, sizeof( d.firmware) - 1);
	  have_firmware = true;
	}
      else if( strncmp( line, "Hw = ", 5) == 0)
	{
	  const char *hex = line + 5;
	  if( strlen( hex) != 32)
	    continue;
	  bool ok = true;
	  for( unsigned i = 0; i < 4; ++i)
	    {
	      char word[9];
	      memcpy( word, hex + 8 * i, 8);
	      word[8] = 0;
	      char *end;
	      d.hardware_id[i] = (uint32_t)strtoul( word, &end, 16);
	      ok = ok && ( end == word + 8);
	    }
	  have_hardware = ok;
	}
    }
  fclose( fp);
  return have_firmware && have_hardware;
}

//! firmware and hardware ID from foo.EEPROM or (firmware 2022) foo.f50.EEPROM
static bool find_larus_description( const char *in_path, const char *base_path, larus_description_t &d)
{
  char path[256];
  strcpy( path, base_path);
  strcat( path, ".EEPROM");
  if( read_larus_description( path, d))
    return true;
  strcpy( path, in_path);
  strcat( path, ".EEPROM");
  return read_larus_description( path, d);
}

static void print_larus_description( const larus_description_t &d)
{
  printf( "Firmware: %s\nHardware: %08x%08x%08x%08x\n", d.firmware,
	  d.hardware_id[0], d.hardware_id[1], d.hardware_id[2], d.hardware_id[3]);
}

//! all valid EEPROM content packed as one record, as in the firmware
static void append_EEPROM_file( void)
{
#define FLASH_DATA_COPY_SIZE_WORDS 128
  uint32_t flash_data_copy[FLASH_DATA_COPY_SIZE_WORDS];
  EEPROM_file_system <LOWEST_UNUSED_EEPROM_ID> flash_data_file(
      (EEPROM_file_system_node *)flash_data_copy, (EEPROM_file_system_node *)flash_data_copy+FLASH_DATA_COPY_SIZE_WORDS);
  flash_data_file.import_all_data( permanent_data_file, false);
  append ( EEPROM_FILE, flash_data_copy, flash_data_file.get_size() / sizeof(uint32_t));
}

//! one verified record of an *.lrsx file
typedef struct
{
  size_t position;	//!< word index of the record header
  uint8_t type;
  uint8_t data_words;
} lrsx_record_t;

//! *.lrsx (format version 1 or 2) -> *.lrsx in the present format, trimmed to the flight
//! Record verification and format detection as in the sensor_data_analyzer.
//! Version 1 records without time stamps (BASIC_SENSOR_DATA, MAGNETOMETER_DATA, FLIGHT_EVENT) get the
//! 10 ms clock of the IMU samples, GNSS records get a zero GNSS_ACC (= not reported) if the log has none.
static int convert_lrsx( const char *in_path, const char *base_path, bool keep_all)
{
  ifstream file (in_path, ios::in | ios::binary | ios::ate);
  if (!file.is_open ())
    {
      cout << "Unable to open file\n";
      return -1;
    }
  size_t size_words = (size_t)file.tellg () / sizeof( uint32_t);
  uint32_t *in_data = new uint32_t[size_words + 1];
  file.seekg (0, ios::beg);
  file.read ( (char *)in_data, size_words * sizeof( uint32_t));
  file.close ();

  // pass 1: verify the records
  std::vector <lrsx_record_t> records;
  unsigned version = 1;
  bool any_record_accepted = false;
  unsigned bad_records = 0, zero_size_headers = 0;
  for( size_t pos = 0; pos < size_words; )
    {
      uint32_t *record = in_data + pos;
      const record_header_t header = *(record_header_t *)record;
      if( header.total_size == 0) // cannot advance by its size: step over the header word
	{
	  ++zero_size_headers;
	  ++pos;
	  continue;
	}
      if( pos + header.total_size > size_words) // incomplete last record
	break;
      unsigned data_words = flexible_log_file_t::verify_record_get_size( record, version);
      // the sensor writes the format-switch record already in the new format
      if( data_words == 0 && header.record_type == FILE_FORMAT_VERSION)
	data_words = flexible_log_file_t::verify_record_get_size( record, flexible_log_file_t::FLEXIBLE_LOG_FILE_FORMAT_VERSION);
      // log files opened after a landing (firmware up to 0.8.1-147) lack the FILE_FORMAT_VERSION record
      if( data_words == 0 && not any_record_accepted && version != flexible_log_file_t::FLEXIBLE_LOG_FILE_FORMAT_VERSION)
	{
	  data_words = flexible_log_file_t::verify_record_get_size( record, flexible_log_file_t::FLEXIBLE_LOG_FILE_FORMAT_VERSION);
	  if( data_words != 0)
	    version = flexible_log_file_t::FLEXIBLE_LOG_FILE_FORMAT_VERSION;
	}
      if( data_words == 0)
	++bad_records;
      else
	{
	  any_record_accepted = true;
	  if( header.record_type == FILE_FORMAT_VERSION && data_words == 1)
	    version = record[1];
	  lrsx_record_t r = { pos, header.record_type, (uint8_t)data_words};
	  records.push_back( r);
	}
      pos += header.total_size;
    }
  printf ("lrsx format version %u, %u records, %u bad records, %u zero-size headers skipped\n",
	  version, (unsigned)records.size(), bad_records, zero_size_headers);

  // pass 2: content and flight
  bool have_EEPROM = false, have_description = false, have_GNSS_ACC = false;
  unsigned samples = 0;
  float dynamic_pressure = 0.0f;
  flight_finder_t finder;
  for( const lrsx_record_t &r : records)
    switch( r.type)
      {
      case EEPROM_FILE:
      case EEPROM_FILE_RECORD:
	have_EEPROM = true;
	break;
      case LARUS_DESCRIPTION:
	have_description = true;
	break;
      case GNSS_ACC:
	have_GNSS_ACC = true;
	break;
      case BASIC_SENSOR_DATA:
	if( r.data_words * sizeof( uint32_t) == sizeof( measurement_data_t))
	  dynamic_pressure = ((const measurement_data_t *)( in_data + r.position + 1))->pitot_pressure;
	++samples;
	break;
      case IMU_DATA:
	++samples;
	break;
      case PRESSURE_DATA:
	if( r.data_words * sizeof( uint32_t) == sizeof( pressure_data_timed_t))
	  dynamic_pressure = ((const pressure_data_timed_t *)( in_data + r.position + 1))->dynamic_pressure;
	break;
      case GNSS_DATA:
      case D_GNSS_DATA:
	{
	  D_GNSS_coordinates_t c = D_GNSS_coordinates_t(); // a shorter GNSS_DATA record leaves the rest zero
	  size_t bytes = r.data_words * sizeof( uint32_t);
	  memcpy( (void *)&c, in_data + r.position + 1, bytes < sizeof( c) ? bytes : sizeof( c));
	  finder.on_GNSS( samples, c.sat_fix_type, c.velocity[NORTH], c.velocity[EAST], dynamic_pressure, &c.year);
	}
	break;
      default:
	break;
      }

  const std::vector <flight_window_t> windows = finder.get_windows( samples, keep_all);

  // older firmware: description and configuration from the *.EEPROM text written with the log
  larus_description_t description;
  bool add_description = false, add_EEPROM = false;
  if( not have_description)
    {
      add_description = find_larus_description( in_path, base_path, description);
      if( add_description)
	print_larus_description( description);
      else
	printf( "no firmware / hardware ID found, LARUS_DESCRIPTION not written\n");
    }
  if( not have_EEPROM)
    {
      add_EEPROM = read_meta_data_file ( (char *)in_path);
      if( not add_EEPROM)
	printf ("no configuration found: the sensor_data_analyzer cannot process the output\n");
    }

  // pass 3: write, one file per flight
  for( unsigned w = 0; w < windows.size(); ++w)
  {
  const unsigned first_sample = windows[w].first, end_sample = windows[w].end;
  char path[256];
  output_path( path, base_path, "_v2", w, windows.size()); // never the input file
  if (not flex_file.open (path))
    {
      printf ("Unable to open output file\n");
      delete[] in_data;
      return -1;
    }
  uint32_t file_format_version = flexible_log_file_t::FLEXIBLE_LOG_FILE_FORMAT_VERSION;
  append( FILE_FORMAT_VERSION, file_format_version);
  if( add_description)
    append( LARUS_DESCRIPTION, description);
  if( add_EEPROM)
    append_EEPROM_file();

  int32_t clock_ms = 0; // IMU clock for version 1 records
  unsigned sample = 0, samples_out = 0, GNSS_records = 0, D_GNSS_records = 0;
  for( const lrsx_record_t &r : records)
    {
      const uint32_t *data = in_data + r.position + 1;
      const bool is_sample = r.type == BASIC_SENSOR_DATA || r.type == IMU_DATA;
      if( is_sample && sample >= end_sample)
	break;
      const bool before = sample < first_sample;
      if( is_sample)
	++sample;

      switch( r.type)
	{
	case FILE_FORMAT_VERSION: // written above
	  break;
	// configuration and state: kept also before the cut
	case LARUS_DESCRIPTION:
	case EEPROM_FILE:
	case EEPROM_FILE_RECORD:
	case SENSOR_STATUS:
	case MEMORY_STATUS:
	  append( (flexible_log_file_record_type)r.type, data, r.data_words);
	  break;
	case BASIC_SENSOR_DATA:
	  {
	    measurement_data_t m;
	    if( before || r.data_words * sizeof( uint32_t) != sizeof( m))
	      break;
	    memcpy( (void *)&m, data, sizeof( m));
	    clock_ms += 10;

	    imu_data_timed_t imu;
	    imu.acc = m.acc;
	    imu.gyro = m.gyro;
	    imu.mag = m.mag;
	    imu.timestamp = clock_ms;
	    append( IMU_DATA, imu);

	    pressure_data_timed_t pressures;
	    pressures.dynamic_pressure = m.pitot_pressure;
	    pressures.absolute_pressure = m.static_pressure;
	    pressures.timestamp = clock_ms;
	    append( PRESSURE_DATA, pressures);

	    supplementary_data_t supplementary;
	    supplementary.sensor_temperature = m.static_sensor_temperature;
	    supplementary.supply_voltage = m.supply_voltage;
	    append( SUPPLEMENTARY_DATA, supplementary);
	    ++samples_out;
	  }
	  break;
	case IMU_DATA:
	  if( before)
	    break;
	  if( r.data_words * sizeof( uint32_t) == sizeof( imu_data_timed_t))
	    clock_ms = ((const imu_data_timed_t *)data)->timestamp;
	  append( IMU_DATA, data, r.data_words);
	  ++samples_out;
	  break;
	case MAGNETOMETER_DATA:
	  if( before)
	    break;
	  if( r.data_words * sizeof( uint32_t) == sizeof( float3vector)) // version 1: no time stamp
	    {
	      magnetometer_data_timed_t mag;
	      memcpy( (void *)&mag.induction, data, sizeof( float3vector));
	      mag.timestamp = clock_ms;
	      append( MAGNETOMETER_DATA, mag);
	    }
	  else
	    append( MAGNETOMETER_DATA, data, r.data_words);
	  break;
	case FLIGHT_EVENT:
	  if( before)
	    break;
	  if( r.data_words == 1) // version 1: no time stamp
	    {
	      uint32_t event[2] = { data[0], (uint32_t)clock_ms};
	      append( FLIGHT_EVENT, event, 2);
	    }
	  else
	    append( FLIGHT_EVENT, data, r.data_words);
	  break;
	case GNSS_DATA:
	case D_GNSS_DATA:
	  if( before)
	    break;
	  if( not have_GNSS_ACC)
	    {
	      GNSS_noise_t noise = GNSS_noise_t(); // zero = "not reported"
	      append( GNSS_ACC, noise);
	    }
	  append( (flexible_log_file_record_type)r.type, data, r.data_words);
	  if( r.type == D_GNSS_DATA)
	    ++D_GNSS_records;
	  else
	    ++GNSS_records;
	  break;
	default: // all other records unchanged
	  if( before)
	    break;
	  append( (flexible_log_file_record_type)r.type, data, r.data_words);
	  break;
	}
    }

  flex_file.close ();
  printf ("%u samples, %u GNSS + %u D-GNSS epochs -> %s\n", samples_out, GNSS_records, D_GNSS_records, path);
  }

  delete[] in_data;
  return 0;
}

int main (int argc, char *argv[])
{
#ifndef _WIN32
  // avoid using FE_UNDERFLOW as it may occur occasionally when filters decay
  feenableexcept ( FE_DIVBYZERO | FE_INVALID | FE_OVERFLOW);
#endif

  bool keep_all = false;
  if( argc == 3 && strcmp( argv[1], "-a") == 0)
    {
      keep_all = true;
      argv[1] = argv[2];
      argc = 2;
    }
  if ((argc != 2))
    {
      printf ("usage: %s [-a] infile.f37 | infile.f46 | infile.f48 | infile.f50 | infile.f94 | infile.f99 | infile.BIN | infile.FLG | infile.lrsx\n"
	      "*.f37, *.f50, *.f46 .. *.f99 (2021), *.BIN (2019), *.FLG (2020): writes infile.lrsx, reads infile.EEPROM or infile.fNN.EEPROM (configuration, firmware and hardware ID)\n"
	      "*.lrsx (format version 1 or 2): writes infile_v2.lrsx in the present format\n"
	      "data earlier than %u s before the takeoff and later than %u s after the landing are dropped,\n"
	      "-a: keep all data\n", argv[0], TRIM_MARGIN_S, TRIM_MARGIN_S);
      return -1;
    }

  char base_path[256];
  if( strlen( argv[1]) >= sizeof( base_path) - 16)
    {
      cout << "File path too long\n";
      return -1;
    }
  strcpy( base_path, argv[1]);
  char *extension = strrchr (base_path, '.');
  bool f50_format = extension != 0 && strcmp (extension, ".f50") == 0;
  bool lrsx_format = extension != 0 && strcmp (extension, ".lrsx") == 0;
  bool bin2019_format = extension != 0 && ( strcmp (extension, ".BIN") == 0 || strcmp (extension, ".bin") == 0);
  bool flg2020_format = extension != 0 && ( strcmp (extension, ".FLG") == 0 || strcmp (extension, ".flg") == 0);
  const unsigned words_2021 = extension != 0 ? format_2021_words( extension) : 0;
  if (extension == 0 || ( strcmp (extension, ".f37") != 0 && not f50_format && not lrsx_format && not bin2019_format
      && not flg2020_format && words_2021 == 0))
    {
      cout << "Invalid file extension, expecting .f37, .f46, .f48, .f50, .f94, .f99, .BIN, .FLG or .lrsx\n";
      return -1;
    }
  *extension = 0;
  if( lrsx_format)
    return convert_lrsx( argv[1], base_path, keep_all);

  const unsigned record_size = f50_format ? sizeof( observations_f50_t) : sizeof( legacy_observations_type);

  ifstream file (argv[1], ios::in | ios::binary | ios::ate);
  if (!file.is_open ())
    {
      cout << "Unable to open file\n";
      return -1;
    }

  if (not read_meta_data_file (argv[1]))
    {
      printf ("Unable to open meta data file\n");
      return -1;
    }

  char path[256];
  larus_description_t description;
  bool have_description = find_larus_description( argv[1], base_path, description);
  if( have_description)
    print_larus_description( description);
  else
    printf( "%s: no firmware / hardware ID found, LARUS_DESCRIPTION not written\n", base_path);

  streampos size = file.tellg ();
  unsigned records = size / record_size;
  char *in_data;
  if( bin2019_format || flg2020_format || words_2021 != 0) // -> *.f37 samples
    {
      size_t size_words = (size_t)size / sizeof( uint32_t);
      uint32_t *words = new uint32_t[size_words + 1];
      file.seekg (0, ios::beg);
      file.read ( (char *)words, size_words * sizeof( uint32_t));
      file.close ();
      std::vector <legacy_observations_type> f37_samples;
      if( words_2021 != 0)
	convert_2021( words, size_words, words_2021, f37_samples);
      else
	convert_prototype( words, size_words, flg2020_format, f37_samples);
      delete[] words;
      records = (unsigned)f37_samples.size();
      in_data = new char[records * sizeof( legacy_observations_type) + 1];
      memcpy( in_data, (const void *)f37_samples.data(), records * sizeof( legacy_observations_type));
    }
  else
    {
      if( size % record_size)
	printf ("ignoring %u bytes after the last complete record\n", (unsigned)( size % record_size));
      in_data = new char[size];
      file.seekg (0, ios::beg);
      file.read ( in_data, size);
      file.close ();
    }
  if( f50_format)
    printf ("*.f50: low-cost IMU, second pressure sensor and ambient air data are not converted\n");

  flight_finder_t finder;
  if( not keep_all)
    find_flight( in_data, records, f50_format, finder);
  const std::vector <flight_window_t> windows = finder.get_windows( records, keep_all);

  // one file per flight
  for( unsigned w = 0; w < windows.size(); ++w)
  {
  const unsigned first_sample = windows[w].first, end_sample = windows[w].end;
  output_path( path, base_path, "", w, windows.size());
  if (not flex_file.open (path))
    {
      printf ("Unable to open output file\n");
      delete[] in_data;
      return -1;
    }

  uint32_t file_format_version = flexible_log_file_t::FLEXIBLE_LOG_FILE_FORMAT_VERSION;
  append( FILE_FORMAT_VERSION, file_format_version);

  if( have_description)
    append( LARUS_DESCRIPTION, description);

  append_EEPROM_file();

  // fake system state in lack of hardware information
  system_state = GNSS_AVAILABLE | MTI_SENSOR_AVAILABE | MS5611_STATIC_AVAILABLE | PITOT_SENSOR_AVAILABLE;
  bool system_state_written = false;

  int32_t local_clock_ms = 0; // the f37 samples are 10 ms apart, 0 would mean "no data yet" to the organizer
  int32_t nano = 0;
  unsigned GNSS_records = 0, D_GNSS_records = 0;

  legacy_observations_type sample;
  if( first_sample > 0) // the GNSS epoch current at the cut is not new: start with the next one
    {
      get_sample( in_data, first_sample - 1, f50_format, sample);
      nano = sample.c.nano;
    }
  for (unsigned i = first_sample; i < end_sample; ++i)
    {
      get_sample( in_data, i, f50_format, sample);
      const measurement_data_t &m = sample.m;
      const legacy_coordinates_t &l = sample.c;
      local_clock_ms += 10;

      uint32_t new_system_state = system_state;
      if( l.sat_fix_type & SAT_HEADING)
	new_system_state |= D_GNSS_AVAILABLE;
      else
	new_system_state &= ~D_GNSS_AVAILABLE;
      if( new_system_state != system_state || not system_state_written)
	{
	  system_state = new_system_state;
	  append( SENSOR_STATUS, system_state);
	  system_state_written = true;
	}

      imu_data_timed_t imu;
      imu.acc = m.acc;
      imu.gyro = m.gyro;
      imu.mag = m.mag;
      imu.timestamp = local_clock_ms;
      append( IMU_DATA, imu);

      pressure_data_timed_t pressures;
      pressures.dynamic_pressure = m.pitot_pressure;
      pressures.absolute_pressure = m.static_pressure;
      pressures.timestamp = local_clock_ms;
      append( PRESSURE_DATA, pressures);

      supplementary_data_t supplementary;
      supplementary.sensor_temperature = m.static_sensor_temperature;
      supplementary.supply_voltage = m.supply_voltage;
      append( SUPPLEMENTARY_DATA, supplementary);

      if (l.nano == nano) // no new GNSS epoch (10 Hz)
	continue;
      nano = l.nano;

      D_GNSS_coordinates_t c = D_GNSS_coordinates_t();
      c.latitude = l.latitude;
      c.longitude = l.longitude;
      c.GNSS_MSL_altitude = -l.position[DOWN];
      c.velocity = l.speed;
      c.speed_acc = l.speed_acc;
      c.year = l.year;
      c.month = l.month;
      c.day = l.day;
      c.hour = l.hour;
      c.minute = l.minute;
      c.second = l.second;
      c.SATS_number = l.SATS_number;
      c.sat_fix_type = l.sat_fix_type;
      c.nano = l.nano;
      c.geo_sep_dm = l.geo_sep_dm;
      c.relPosNED = l.relPosNED;
      c.relPosHeading = l.relPosHeading;

      GNSS_noise_t noise = GNSS_noise_t(); // not recorded in *.f37: zero = "not reported"
      append( GNSS_ACC, noise);

      if( (c.sat_fix_type & 0x03) == (SAT_FIX | SAT_HEADING))
	{
	  append( D_GNSS_DATA, &c, sizeof( D_GNSS_coordinates_t) / sizeof(uint32_t));
	  ++D_GNSS_records;
	}
      else
	{
	  append( GNSS_DATA, &c, sizeof( GNSS_coordinates_t) / sizeof(uint32_t));
	  ++GNSS_records;
	}
    }

  flex_file.close ();
  printf ("%u samples, %u GNSS + %u D-GNSS epochs -> %s\n", end_sample - first_sample, GNSS_records, D_GNSS_records, path);
  }

  delete[] in_data;
  return 0;
}
