from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from background_tasks import BackgroundTasks, is_active


def test_competing_connections_and_stale_cleanup():
    owners = [BackgroundTasks() for _ in range(16)]
    key = ('test', 's', 'id')
    with ThreadPoolExecutor(max_workers=8) as pool:
        winners = [job for job in pool.map(lambda owner: owner.try_start(*key), owners) if job]
    job, = winners
    job.cancel()
    assert job.owner.try_start('test', 's', 'next') is None
    assert job.owner.snapshot()[-1][1] == 'cancelling'
    job.finish('cancelled')
    retry = job.owner.try_start(*key)
    job.finish('failed')
    assert is_active(*key)
    retry.finish('succeeded')
    assert [state for _, state in job.owner.snapshot()] == ['cancelled', 'succeeded']


def test_scoped_cancellation_and_late_client_registration():
    owner = BackgroundTasks()
    first = owner.try_start('first', 'a', 'id')
    second = owner.try_start('second', 'b', 'id')
    owner.cancel_session('a')
    calls = []
    first.on_cancel(lambda: calls.append(is_active('first', 'a', 'id')))
    assert calls == [True] and not second.cancel_event.is_set()
    owner.close()
    assert second.cancel_event.is_set() and calls == [True]
    assert owner.try_start('third', 'b', 'id') is None
    first.finish('cancelled')
    second.finish('cancelled')
