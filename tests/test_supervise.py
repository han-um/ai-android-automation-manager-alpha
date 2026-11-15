from app import single
from app.supervise import FIRST_DELAY, HEALTHY_SECONDS, MAX_DELAY, next_delay


def test_restart_delay_grows_when_dying_repeatedly_and_resets_after_a_healthy_run():
    delay, seen = FIRST_DELAY, []
    for _ in range(8):  # 띄우자마자 죽기를 반복
        seen.append(delay)
        delay = next_delay(delay, ran_seconds=2)
    assert seen == [10, 20, 40, 80, 160, 320, 600, 600] and max(seen) == MAX_DELAY
    assert next_delay(delay, ran_seconds=HEALTHY_SECONDS) == FIRST_DELAY


def test_single_instance_lock():
    assert single.acquire("phone-automation-test-lock")
    assert not single.acquire("phone-automation-test-lock")
