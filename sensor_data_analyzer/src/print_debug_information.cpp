#include "stdio.h"
#include "stdint.h"
#include "signal_flight_event.h"

const char *event_name[] =
      { "NO_EVENT",
	"MAG_CALIBRATION_DONE",
	"EXT_MAG_CALIBRATION_DONE",
	"AIR_DENSITY_MODIFIED",
	"EEPROM_CONFIGURATION_CHANGED",
	"CAN_COMMAND_RECEIVED",
	"DEBUGGER_EVENT",
	"ACCELERATION_CALIBRATION_DONE",
	"GNSS_LOG"
      };
const char *communicator_command[] =
  { "NO_COMMAND",
    "MEASURE_CALIB_LEFT",
    "MEASURE_CALIB_RIGHT",
    "MEASURE_CALIB_LEVEL",
    "SET_SENSOR_ROTATION",
    "FINE_TUNE_CALIB",
    "TIME_CONSTANT_CHANGED",
    "TUNE_PRESSURE_GAUGES",
    "GNSS_CONFIG_CHANGED",
    "HORIZON_LOCK_CHANGED",
    "SIMULATE_LANDING"	// keep in sync with communicator_command_t
  };
const char *debug_point_text[] =
  { "UNSPECIFIED_ERROR",
    "GNSS_TIMEOUT_HALF",
    "GNSS_TIMEOUT_FULL",
    "GNSS_DATA_ERROR",
    "GNSS_RECOVERED",
    "GNSS_STALE_EPOCH",
    "CAN_QUEUE_OVERFLOW",
    "CAN_BUS_ERROR",
    "CAN_BUS_OK",
    "NMEA_TO_CAN",
    "CAN_TO_NMEA",
    "MAG_CALIBRATION_IMPLAUSIBLE"	// keep in sync with debug_points (signal_flight_event.h)
  };

//! CAN_BUS_ERROR value: CAN_ESR bits 0..2 + 4..6, TX error counter in 8..15
static void
print_CAN_bus_error (unsigned time, unsigned value)
{
  static const char *LEC_text[] =
    { "none", "stuff", "form", "ACK", "bit recessive", "bit dominant", "CRC", "set by software" };
  printf ("@ %d: Debug: CAN_BUS_ERROR %s%s%slast error: %s, TX errors: %u\n", time,
	  (value & 4) ? "bus-off " : "", (value & 2) ? "passive " : "", (value & 1) ? "warning " : "",
	  LEC_text[(value >> 4) & 7], value >> 8);
}

//! NMEA_TO_CAN / CAN_TO_NMEA value: parameter_type in bits 12..15, value in 0..11,
//! see parameter_log_value() (parameter_setting.h)
static void
print_gateway_event (unsigned time, const char *direction, unsigned value)
{
  unsigned v = value & 0xfff;
  switch (value >> 12)
    {
    case 0:
      printf ("@ %d: Debug: %s MC %.2f m/s\n", time, direction, v * 0.01);
      break;
    case 1:
      printf ("@ %d: Debug: %s ballast %.3f\n", time, direction, v * 0.001);
      break;
    case 2:
      printf ("@ %d: Debug: %s bugs %u %%\n", time, direction, v);
      break;
    case 3:
      printf ("@ %d: Debug: %s QNH %.1f hPa\n", time, direction, 800.0 + v * 0.1);
      break;
    case 4:
      printf ("@ %d: Debug: %s mode %s\n", time, direction, v ? "speed to fly" : "vario");
      break;
    default:
      printf ("@ %d: Debug: %s value: %04x\n", time, direction, value);
      break;
    }
}

void
print_flight_event_info (uint32_t debug_data, unsigned time)
{
  switch (debug_data & 0xff)
    {
    case MAG_CALIBRATION_DONE:
    case EXT_MAG_CALIBRATION_DONE:
    case AIR_DENSITY_MODIFIED:
    case EEPROM_CONFIGURATION_CHANGED:
    case ACCELERATION_CALIBRATION_DONE:
      printf ("@ %d: Event: %s\n", time, event_name[debug_data & 0xff]);
      return;

    case CAN_COMMAND_RECEIVED:
      {
	unsigned command = (debug_data >> 8) & 0xff;
	if (command < (sizeof(communicator_command) / sizeof(char*)))
	  printf ("@ %d: CAN command %s\n", time, communicator_command[command]);
	else
	  printf ("@ %d: CAN command %u\n", time, command);
      }
      return;

    case GNSS_LOG:
      printf ("@ %d: GNSS log: %04x\n", time, debug_data >> 16);
      return;

    case DEBUGGER_DATA:
      {
	unsigned debug_point = (debug_data >> 8) & 0xff;
	unsigned value = debug_data >> 16;
	switch (debug_point)
	  {
	  case CAN_BUS_ERROR:
	    print_CAN_bus_error (time, value);
	    return;
	  case CAN_BUS_OK:
	    if (value == 0)
	      printf ("@ %d: Debug: CAN_BUS_OK first time after power-up\n", time);
	    else
	      printf ("@ %d: Debug: CAN_BUS_OK after %u s\n", time, value);
	    return;
	  case NMEA_TO_CAN:
	  case CAN_TO_NMEA:
	    print_gateway_event (time, debug_point_text[debug_point], value);
	    return;
	  case MAG_CALIBRATION_IMPLAUSIBLE: // value: isotropy * 1000, < 0 mirrored, -32768 not finite
	    if ((int16_t) value == -32768)
	      printf ("@ %d: Debug: MAG_CALIBRATION_IMPLAUSIBLE, calibration rejected, isotropy not finite\n", time);
	    else
	      printf ("@ %d: Debug: MAG_CALIBRATION_IMPLAUSIBLE, calibration rejected, isotropy %.3f%s\n", time,
		      (double) (int16_t) value * 0.001, (int16_t) value < 0 ? " (mirrored)" : "");
	    return;
	  default:
	    break;
	  }
	if (debug_point < (sizeof(debug_point_text) / sizeof(char*)))
	  {
	    printf ("@ %d: Debug: %s value: %04x\n", time, debug_point_text[debug_point], debug_data >> 16);
	    return;
	  }
      }
      break;

    case NO_EVENT:
    default:
      break;
    }

  printf ("@ %d: Unknown event: %08x\n", time, debug_data);
}

