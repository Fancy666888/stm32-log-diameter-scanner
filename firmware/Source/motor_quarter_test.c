#include "motor_quarter_test.h"
#include "motor_emm.h"

/* 1.8-degree motor, 16 microsteps, 1:1 shaft: configure test_config.h first. */
#define TEST_SPEED_MRPM 3000u
#define WAIT_FEEDBACK_MS 10000u
#define PREPARE_TIMEOUT_MS 5000u
#define MOVE_TIMEOUT_MS 15000u
#define STOP_TIMEOUT_MS 2000u

enum TestState { WAIT_FEEDBACK, PREPARING, MOVING, STOPPING_OK, STOPPING_ERROR, FINISHED };
static enum TestState state;
static uint32_t started;
static unsigned quarter;
static int32_t target;

void motor_quarter_test_init(uint32_t now)
{
    state = WAIT_FEEDBACK; started = now; quarter = 0; target = 0;
    motor_test_report("\r\nMOTOR 4x90 TEST: auto start after 3 seconds; reset to repeat.\r\n");
    motor_test_report("Waiting for Emm TTL feedback; PC and motor 115200 8N1.\r\n");
}
static void stop_with_error(uint32_t now, const char *message)
{
    motor_test_report(message);
    motor_stop(now); state = STOPPING_ERROR; started = now;
}
void motor_quarter_test_step(uint32_t now)
{
    if (state == FINISHED) return;
    if (state == WAIT_FEEDBACK) {
        if ((uint32_t)(now-started) >= 3000u && motor_available(now) && motor_prepare(now)) {
            state = PREPARING; started = now;
            motor_test_report("Motor feedback OK; enable, stop and set current angle zero.\r\n");
        } else if ((uint32_t)(now-started) >= WAIT_FEEDBACK_MS) {
            motor_test_report("ERROR: no ready motor feedback. Check power, TX/RX, GND and Emm settings.\r\n");
            state = FINISHED;
        }
    } else if (state == PREPARING) {
        if (motor_fault()) stop_with_error(now, "ERROR: motor prepare/feedback fault; sending STOP.\r\n");
        else if (motor_prepared(now)) {
            quarter = 1; target = 90000;
            if (!motor_move(target, TEST_SPEED_MRPM, now)) stop_with_error(now, "ERROR: move command failed; sending STOP.\r\n");
            else { state = MOVING; started = now; motor_test_report("MOVE 1/4: target 90 degrees.\r\n"); }
        } else if ((uint32_t)(now-started) >= PREPARE_TIMEOUT_MS) stop_with_error(now, "ERROR: motor prepare timeout; sending STOP.\r\n");
    } else if (state == MOVING) {
        if (motor_fault()) stop_with_error(now, "ERROR: motor fault or feedback timeout; sending STOP.\r\n");
        else if (motor_settled(target, now)) {
            if (quarter == 4) {
                motor_test_report("ARRIVED 360 degrees; sending STOP.\r\n");
                motor_stop(now); state = STOPPING_OK; started = now;
            } else {
                static const char *const messages[] = {"", "", "MOVE 2/4: target 180 degrees.\r\n", "MOVE 3/4: target 270 degrees.\r\n", "MOVE 4/4: target 360 degrees.\r\n"};
                ++quarter; target = (int32_t)quarter * 90000;
                if (!motor_move(target, TEST_SPEED_MRPM, now)) stop_with_error(now, "ERROR: move command failed; sending STOP.\r\n");
                else { started = now; motor_test_report(messages[quarter]); }
            }
        } else if ((uint32_t)(now-started) >= MOVE_TIMEOUT_MS) stop_with_error(now, "ERROR: target not reached in time; sending STOP.\r\n");
    } else if (motor_stopped(now)) {
        motor_test_report(state == STOPPING_OK ? "PASS: four 90 degree moves and stop confirmed.\r\n" : "Stopped after error. Reset to retry.\r\n");
        state = FINISHED;
    } else if ((uint32_t)(now-started) >= STOP_TIMEOUT_MS) {
        motor_test_report("ERROR: stop feedback not confirmed; cut motor power and check wiring.\r\n");
        state = FINISHED;
    }
}
