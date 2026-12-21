"""Topological scheduling within an approved canvas scope. Never retries a provider."""
from collections import Counter
from contextvars import copy_context
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

from little_crew.runtime.process_runner import ProcessCancelled


def parents(order, incoming):
    return {key: list(dict.fromkeys(parent for ids in incoming[key].values() for parent in ids))
            for key in order}


def priority(order, dependencies):
    """Prefer prerequisites on longer branches. Ties keep the canvas order."""
    depth = dict.fromkeys(order, 0)
    for key in reversed(order):
        for parent in dependencies[key]:
            depth[parent] = max(depth[parent], depth[key]+1)
    return sorted(order, key=depth.get, reverse=True)


def execute(order, incoming, resources, limit, worker, publish, boundary, try_dispatch):
    deps = parents(order, incoming)
    pending = dict.fromkeys(priority(order, deps))
    occupied, futures, settled = Counter(), {}, set()
    capacity = {"engine:cloud-image": 2}
    stopped = False
    with ThreadPoolExecutor(max_workers=limit, thread_name_prefix="canvas-node") as pool:
        while pending or futures:
            if not stopped:
                for node in tuple(pending):
                    if len(futures) >= limit:
                        break
                    if not settled.issuperset(deps[node]) or any(
                            occupied[r] >= capacity.get(r, 1) for r in resources[node]):
                        continue
                    allowed = (try_dispatch() if futures and try_dispatch else
                               boundary() if boundary else True)
                    if allowed is None:
                        break  # Paused: first drain already submitted workers.
                    if not allowed:
                        stopped = True
                        break
                    pending.pop(node)
                    occupied.update(resources[node])
                    futures[pool.submit(copy_context().run, worker, node)] = node
            if not futures:
                if pending and not stopped:
                    raise ValueError("计划存在未满足的依赖，已停止派发。")
                break
            done, _ = wait(futures, return_when=FIRST_COMPLETED)
            for future in done:
                node = futures.pop(future)
                occupied.subtract(resources[node])
                try:
                    result = future.result()
                except ProcessCancelled:
                    stopped = True
                    continue
                # Stop means no new dispatch. A different worker may already have
                # returned paid media or be finishing the local download.
                publish(node, result)
                settled.add(node)
    return not stopped
