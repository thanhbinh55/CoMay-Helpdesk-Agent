"""Use independent connections and synchronize just before dispatch."""

import multiprocessing
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from gomay.helpdesk.shop import ShopService, ShopStore


def _dispatch(path, plan, approval, barrier):
    service = ShopService(ShopStore(path), lambda q, sku: [], lambda event: None)
    barrier.wait(timeout=10)
    return service.dispatch(plan.session, plan.write, plan, approval)


def _process(path, plan, approval, barrier, out):
    out.put(_dispatch(path, plan, approval, barrier))


def _race_processes(path, work):
    ctx = multiprocessing.get_context("spawn")
    barrier = ctx.Barrier(2)
    out = ctx.Queue()
    workers = [ctx.Process(target=_process, args=(path, p, a, barrier, out)) for p, a in work]
    try:
        for worker in workers:
            worker.start()
        results = [out.get(timeout=15) for _ in workers]
        for worker in workers:
            worker.join(timeout=5)
            assert worker.exitcode == 0
        return results
    finally:
        for worker in workers:
            if worker.is_alive():
                worker.kill()
                worker.join()
        out.close()


@pytest.mark.parametrize("processes", [False, True])
@pytest.mark.parametrize("same_request", [True, False])
def test_X01_atomic_last_item(shop, session, exchange, decide, processes, same_request):
    work = []
    for i, order in enumerate(("GM1030", "GM1031")):
        owner = session.model_copy(update={"customer_id": f"C0{i + 1}"})
        call = exchange.model_copy(
            update={"args": exchange.args.model_copy(update={"order_id": order, "sku": "KB60"})}
        )
        plan = shop.propose(owner, call, [])
        approval = decide(plan)
        shop.record_decision(owner, approval)
        work.append((plan, approval))
    if same_request:
        work[1] = work[0]
    if processes:
        results = _race_processes(shop.store.path, work)
    else:
        barrier = Barrier(2)
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(_dispatch, shop.store.path, p, a, barrier) for p, a in work]
            results = [f.result(timeout=15) for f in futures]

    if same_request:
        assert results[0].ok and results[0].data == results[1].data
    else:
        assert [r.error for r in results if not r.ok] == ["STALE_APPROVAL"]
    after = shop.snapshot()
    assert after["inventory"]["KB60"] == 0
    assert len(after["operations"]) == 1
    assert sum(o["status"] == "exchanged" and o["sku"] == "KB60" for o in after["orders"]) == 1
