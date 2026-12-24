/***********************************************************************//**
 * @file		inslib_ins_runner.h
 * @brief		INSLIB full INS (ins.c) running in parallel to the Larus
 * 			navigator, for comparison with the ins_vel AHRS
 * @license 		This project is released under the GNU Public License GPL-3.0
 *
 * The INS gets the measurements ins_vel gets, prepared the same way
 * (see AHRS_ins_vel.cpp): the calibrated IMU signals of the navigator, the
 * calibrated and slope-limited magnetometer in units of the expected field
 * strength, the GNSS velocity with the same noise model and delay, the
 * D-GNSS heading with the same antenna correction, and the same zero
 * velocity update. In addition the full INS gets the GNSS position (ins_vel
 * has no position state). It initializes itself (auto_init) from the first
 * usable fix and runs with the INSLIB default tuning.
 *
 * Nothing flows back into the navigator.
 **************************************************************************/

#ifndef SRC_INSLIB_INS_RUNNER_H_
#define SRC_INSLIB_INS_RUNNER_H_

#include <system_configuration.h>

#if INSLIB_INS_COMPARISON

#include <cstring>
#include <cstdlib>
#include <cstdio>
#include <string>
#include <cmath>
#include <fenv.h>
#include "ins.h"
#include "GNSS.h"
#include "data_structures.h"
#include "NAV_tuning_parameters.h"
#include "persistent_data.h"
#include "navigator.h"

// copies of the private constants in AHRS_ins_vel.cpp: keep in step
#define INSLIB_MIN_GNSS_SPEED_ACC		0.1f
#define INSLIB_DEFAULT_VERTICAL_SPEED_RATIO	2.0f
#define INSLIB_MIN_VERTICAL_SPEED_RATIO		1.0f
#define INSLIB_MAX_VERTICAL_SPEED_RATIO		4.0f
#define INSLIB_MIN_GNSS_HEADING_ACC		(0.16f * M_PI_F / 180.0f)

//! one output row, columns see inslib_fields() in parquet_export.cpp
struct inslib_output_t
{
  int32_t inslib_state;		//!< 0: off, 1: initialized, 2: ready (ins_is_ready)
  float inslib_rpy[3];		//!< roll, pitch, yaw / rad
  float inslib_rpy_stddev[3];	//!< 1-sigma / rad
  float inslib_vel[3];		//!< NED / m/s
  double inslib_lat;		//!< degrees
  double inslib_lon;		//!< degrees
  float inslib_alt_msl;		//!< m (ellipsoid height - geoid separation of the last fix)
  float inslib_acc_bias[3];	//!< body / m/s^2
  float inslib_gyr_bias[3];	//!< body / rad/s
  int32_t inslib_gnss_used;	//!< cumulative GNSS fusions
  int32_t inslib_reinit;	//!< cumulative re-acquisitions + health resets
  float inslib_gnss_vel_residual; //!< |velocity residual| of the last GNSS fusion / m/s
  int32_t insvel_valid;		//!< ins_vel filter initialized
  float insvel_rpy[3];		//!< ins_vel roll, pitch, yaw / rad (no outage crossfade)
  float insvel_vel[3];		//!< ins_vel velocity NED / m/s
  float insvel_acc_bias[3];	//!< ins_vel accelerometer bias / m/s^2
  float insvel_gyr_bias[3];	//!< ins_vel gyro bias / rad/s
  int32_t gnss_fallback;	//!< navigator outputs from the GNSS-free AHRS (outage)
  int32_t inslib_zupt_fed;	//!< 1: our zero velocity update (on ground, standing) fed this sample
  int32_t inslib_auto_zupt;	//!< INSLIB's own automatic ZUPT/ZARU triggers, cumulative
  int32_t inslib_auto_zupt_active; //!< ins_auto_zupt_active(): INSLIB's detector fired this sample
  int32_t inslib_downweighted;	//!< fusions chi2-downweighted, cumulative
};
// naturally aligned, no padding: packed into the Parquet record as it is
static_assert( sizeof( inslib_output_t) == 168, "inslib_output_t layout");

class inslib_ins_runner_t
{
public:
  inslib_ins_runner_t( void)
  {
    filter = new ins_t;
    memset( filter, 0, sizeof( ins_t));
    memset( &noise, 0, sizeof( noise));
    memset( &out, 0, sizeof( out));
  }

  ~inslib_ins_runner_t( void)
  {
    delete filter;
  }

  //! the GNSS receiver accuracy record (logged before the GNSS record of its epoch)
  void on_GNSS_noise( const GNSS_noise_t &n)
  {
    noise = n;
  }

  //! a GNSS epoch has been handed to the organizer: fused with the next IMU sample,
  //! as the navigator does
  void on_GNSS( const D_GNSS_coordinates_t &c)
  {
    gnss = c;
    gnss_new = true;
    if( ( c.sat_fix_type & 0x03) == SAT_FIX_NONE)
      memset( &noise, 0, sizeof( noise));
  }

  //! call after each IMU sample has been processed and reported by the organizer
  void on_IMU( const state_vector_t &sv, const navigator_t &navigator)
  {
    time_us += 10000;

    const float3vector &acc  = sv.body_acc;
    const float3vector &gyro = sv.body_gyro;
    const float3vector &body_induction = sv.body_induction;
    const float3vector &nav_induction  = sv.expected_nav_induction;

    // INSLIB's auto-init takes the magnetometer heading from init.magnetic_n,
    // not from ins_set_world_model(): start once the expected field is known
    if( ! started)
      {
	if( nav_induction.abs() < 1e-6f)
	  {
	    gnss_new = false;
	    report( navigator);
	    return;
	  }
	start( nav_induction);
      }

    ins_measurements_t m;
    memset( &m, 0, sizeof( m));
    m.timestamp = time_us;
    m.strapdown_dt_sec = 0.01f;
    m.acc.is_valid = true;
    m.gyr.is_valid = true;
    for( unsigned i = 0; i < 3; ++i)
      {
	m.acc.data[i] = acc[i];
	m.gyr.data[i] = gyro[i];
      }

    const float field_strength = nav_induction.abs();
    if( field_strength > 1e-6f)
      {
	float magnetic_n[3];
	for( unsigned i = 0; i < 3; ++i)
	  magnetic_n[i] = nav_induction[i] / field_strength;
	ins_set_world_model( filter, NULL, magnetic_n);

	m.mag.is_valid = true;
	for( unsigned i = 0; i < 3; ++i)
	  {
	    m.mag.data[i] = body_induction[i] / field_strength;
	    m.mag.Qll_diag[i] = 0.05f * 0.05f;
	  }
      }

    const unsigned fix_type = gnss.sat_fix_type & 0x03;
    if( gnss_new && ( fix_type & SAT_FIX))
      {
	const double DEG2RAD_D = M_PI / 180.0;
	geo_separation = gnss.geo_sep_dm * 0.1f;

	// position: receiver accuracy, if reported
	const float h_acc = noise.hAcc > 0.0f ? fmaxf( noise.hAcc, 0.5f) : 1.5f;
	const float v_acc = noise.vAcc > 0.0f ? fmaxf( noise.vAcc, 0.75f) : 2.5f;
	m.gnss_pos.is_valid = use_position || ! filter->is_initialized; // auto_init needs a position
	m.gnss_pos.llh[0] = gnss.latitude * DEG2RAD_D;
	m.gnss_pos.llh[1] = gnss.longitude * DEG2RAD_D;
	m.gnss_pos.llh[2] = (double)gnss.GNSS_MSL_altitude + geo_separation;
	m.gnss_pos.Qll_ned[0] = h_acc * h_acc;
	m.gnss_pos.Qll_ned[4] = h_acc * h_acc;
	m.gnss_pos.Qll_ned[8] = v_acc * v_acc;

	// velocity: as AHRS_ins_vel_t
	const float sacc = gnss.speed_acc > INSLIB_MIN_GNSS_SPEED_ACC ? gnss.speed_acc : INSLIB_MIN_GNSS_SPEED_ACC;
	float vertical_ratio = INSLIB_DEFAULT_VERTICAL_SPEED_RATIO;
	if( noise.hAcc > 0.0f && noise.vAcc > 0.0f)
	  {
	    vertical_ratio = noise.vAcc / noise.hAcc;
	    if( vertical_ratio < INSLIB_MIN_VERTICAL_SPEED_RATIO)
	      vertical_ratio = INSLIB_MIN_VERTICAL_SPEED_RATIO;
	    else if( vertical_ratio > INSLIB_MAX_VERTICAL_SPEED_RATIO)
	      vertical_ratio = INSLIB_MAX_VERTICAL_SPEED_RATIO;
	  }
	m.gnss_vel.is_valid = true;
	for( unsigned i = 0; i < 3; ++i)
	  m.gnss_vel.vel_ned[i] = gnss.velocity[i];
	m.gnss_vel.Qll_ned[0] = sacc * sacc;
	m.gnss_vel.Qll_ned[4] = sacc * sacc;
	m.gnss_vel.Qll_ned[8] = vertical_ratio * sacc * vertical_ratio * sacc;
	m.gnss_delay_ms = GNSS_velocity_delay_ms;

#if ! DISABLE_SAT_COMPASS
	if( fix_type == ( SAT_FIX | SAT_HEADING))
	  {
	    const float roll = out.inslib_state ? out.inslib_rpy[0] : sv.euler.roll;
	    float yaw = gnss.relPosHeading
		+ antenna_DOWN_correction * sinf( roll)
		- antenna_RIGHT_correction * cosf( roll);
	    while( yaw > M_PI_F)
	      yaw -= 2.0f * M_PI_F;
	    while( yaw < -M_PI_F)
	      yaw += 2.0f * M_PI_F;
	    m.yaw.is_valid = true;
	    m.yaw.yaw_rad = yaw;
	    m.yaw.stddev_rad = noise.heading_acc > INSLIB_MIN_GNSS_HEADING_ACC ? noise.heading_acc : INSLIB_MIN_GNSS_HEADING_ACC;
	    m.yaw_delay_ms = GNSS_heading_delay_ms;
	  }
#endif
      }
    gnss_new = false;

    // as the navigator: on ground and no fix or (almost) no ground speed
    const float ground_speed = sqrtf( gnss.velocity[NORTH] * gnss.velocity[NORTH]
				      + gnss.velocity[EAST] * gnss.velocity[EAST]);
    m.zero_velocity_update = ( sv.flight_mode == (float)ON_GROUND)
	&& ( fix_type == 0 || ground_speed < 0.3f);

    fenv_t fp_environment;
    feholdexcept( &fp_environment);
    ins_update( filter, &m);
    feclearexcept( FE_UNDERFLOW | FE_INEXACT);
    feupdateenv( &fp_environment);

    out.inslib_zupt_fed = m.zero_velocity_update;
    report( navigator);
  }

  const inslib_output_t & get_output( void) const
  {
    return out;
  }

  const ins_diag_t * get_diag( void) const
  {
    return ins_get_diag( filter);
  }

private:
  void start( const float3vector &nav_induction)
  {
    started = true;
    GNSS_velocity_delay_ms = 10 * ( configuration( GNSS_CONFIGURATION) > GNSS_M9N
				    ? D_GNSS_GNSS_DELAY : SINGLE_GNSS_DELAY);
    GNSS_heading_delay_ms = 10 * D_GNSS_HEADING_DELAY;
    antenna_DOWN_correction  = configuration( ANT_SLAVE_DOWN)  / configuration( ANT_BASELENGTH);
    antenna_RIGHT_correction = configuration( ANT_SLAVE_RIGHT) / configuration( ANT_BASELENGTH);

    ins_init_t init;
    memset( &init, 0, sizeof( init));
    init.time = time_us;
    for( unsigned i = 0; i < 3; ++i)
      init.magnetic_n[i] = nav_induction[i] / nav_induction.abs();
    start_time_us = time_us;
    ins_options_t opt;
    memset( &opt, 0, sizeof( opt));
    opt.auto_init = true;
    opt.mag_field_check_disable = true; // magnetometer in units of the expected field

    // experiments: INSLIB_OPTIONS=<comma separated list>
    //   no_vel_acc_scale	no GNSS velocity noise growth with the acceleration
    //   no_acc_envelope	no decaying acceleration envelope for that growth
    //   loose_gates		wider GNSS velocity gates for entering / leaving the 3D solution
    //   no_chi2		never chi2-downweight a fusion
    //   kalman_100Hz		covariance prediction at the IMU rate (default 20 Hz)
    //   mag_every_sample	fuse the magnetometer at 100 Hz, as ins_vel (default 1 Hz)
    //   no_position		no GNSS position, as ins_vel
    const char *options = getenv( "INSLIB_OPTIONS");
    const std::string o = options ? options : "";
    auto has = [&o]( const char *what) { return o.find( what) != std::string::npos; };
    if( has( "no_vel_acc_scale"))
      {
	opt.gnss_vel_noise_acc_scale_hor = -1.0f;
	opt.gnss_vel_noise_acc_scale_ver = -1.0f;
      }
    if( has( "loose_gates")) // M9N on ground: vertical sigma 2 * sAcc often > 0.3 m/s
      {
	opt.gnss_start_max_horizontal_vel_stddev_mps = 0.5f;
	opt.gnss_start_max_vertical_vel_stddev_mps = 1.0f;
	opt.gnss_stop_max_horizontal_vel_stddev_mps = 1.0f;
	opt.gnss_stop_max_vertical_vel_stddev_mps = 2.0f;
      }
    if( has( "no_acc_envelope"))
      opt.gnss_acc_envelope_tau_sec = -1.0f;
    if( has( "no_chi2"))
      opt.chi2_disable = true;
    if( has( "kalman_100Hz"))
      opt.kalman_update_dt_sec = 0.01f;
    if( has( "mag_every_sample"))
      opt.magnetometer_min_delay_ms = -1;
    use_position = ! has( "no_position");
    if( ! use_position)
      opt.allow_unlimited_deadreckoning = true;
    printf( "INSLIB INS started at sample %ld, options: %s\n", (long)( time_us / 10000), options ? options : "default");

    init_result = ins_init( filter, &init, &opt);
  }

  void report( const navigator_t &navigator)
  {
    out.inslib_state = filter->is_initialized ? ( ins_is_ready( filter) ? 2 : 1) : 0;
    if( filter->is_initialized)
      {
	ins_get_rpy( filter, &out.inslib_rpy[0], &out.inslib_rpy[1], &out.inslib_rpy[2]);
	ins_get_rpy_stddev( filter, &out.inslib_rpy_stddev[0], &out.inslib_rpy_stddev[1], &out.inslib_rpy_stddev[2]);
	ins_get_velocity_ned( filter, out.inslib_vel);
	double llh[3];
	if( ins_get_latlonh( filter, llh))
	  {
	    out.inslib_lat = llh[0] * 180.0 / M_PI;
	    out.inslib_lon = llh[1] * 180.0 / M_PI;
	    out.inslib_alt_msl = (float)( llh[2] - geo_separation);
	  }
	ins_get_bias_acc( filter, out.inslib_acc_bias);
	ins_get_bias_gyr( filter, out.inslib_gyr_bias);
      }
    const ins_diag_t *d = ins_get_diag( filter);
    out.inslib_gnss_used = (int32_t) d->n_gnss_used;
    out.inslib_reinit = (int32_t) ( d->n_reacquire + d->n_health_reset);
    out.inslib_gnss_vel_residual = d->last_gnss_vel_residual_mps;

    const AHRS_ins_vel_t &ins_vel = navigator.get_ins_vel_ahrs();
    out.insvel_valid = ins_vel.is_valid();
    const eulerangle<ftype> e = ins_vel.get_euler();
    out.insvel_rpy[0] = e.roll;
    out.insvel_rpy[1] = e.pitch;
    out.insvel_rpy[2] = e.yaw;
    const float3vector v = ins_vel.get_velocity();
    const float3vector ab = ins_vel.get_acc_bias();
    const float3vector gb = ins_vel.get_gyro_bias();
    for( unsigned i = 0; i < 3; ++i)
      {
	out.insvel_vel[i] = v[i];
	out.insvel_acc_bias[i] = ab[i];
	out.insvel_gyr_bias[i] = gb[i];
      }
    out.gnss_fallback = navigator.is_GNSS_fallback_active();
    out.inslib_auto_zupt = (int32_t) d->n_auto_zupt;
    out.inslib_auto_zupt_active = filter->is_initialized && ins_auto_zupt_active( filter);
    out.inslib_downweighted = (int32_t) d->n_downweighted;
  }

  ins_t *filter;
  GNSS_noise_t noise;
  D_GNSS_coordinates_t gnss = {};
  inslib_output_t out;
  int64_t time_us = 0;
  bool started = false;
  bool gnss_new = false;
  bool use_position = true;
  int64_t start_time_us = 0;
  int init_result = 0;
  float geo_separation = 0.0f;
  int GNSS_velocity_delay_ms = 0;
  int GNSS_heading_delay_ms = 0;
  float antenna_DOWN_correction = 0.0f;
  float antenna_RIGHT_correction = 0.0f;
};

#endif /* INSLIB_INS_COMPARISON */
#endif /* SRC_INSLIB_INS_RUNNER_H_ */
