"""Inspect the stream and retire an explicitly fenced consumer."""
import argparse
import json

from redis import Redis

STREAM = "votes-stream"
GROUP = "vote-workers"

RETIRE = """
for _, values in ipairs(redis.call('XINFO', 'CONSUMERS', KEYS[1], ARGV[1])) do
    local info = {}
    for i = 1, #values, 2 do info[values[i]] = values[i+1] end
    if info.name == ARGV[2] then
        if info.pending ~= 0 or info.idle < tonumber(ARGV[3]) then
            return redis.error_reply('Consumer has pending entries or is not inactive')
        end
        redis.call('XGROUP', 'DELCONSUMER', KEYS[1], ARGV[1], ARGV[2])
        return 1
    end
end
return 0
"""


def snapshot(redis):
    groups = redis.xinfo_groups(STREAM)
    group = next((row for row in groups if row["name"] == GROUP), None)
    if group is None:
        raise RuntimeError("Vote worker group is absent")
    pending = redis.xpending_range(STREAM, GROUP, "-", "+", 1)
    now, micros = redis.time()
    oldest = pending[0] if pending else None
    return {
        "length": redis.xlen(STREAM),
        "lag": group["lag"],
        "pending": group["pending"],
        "oldest_pending_enqueue_age_ms": (
            max(0, now * 1000 + micros // 1000 - int(oldest["message_id"].split("-")[0]))
            if oldest else None
        ),
        "oldest_pending_delivery_idle_ms": oldest["time_since_delivered"] if oldest else None,
        "consumers": redis.xinfo_consumers(STREAM, GROUP),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--retire", metavar="CONSUMER")
    parser.add_argument("--fenced", action="store_true", help="Confirm this exact consumer process was stopped")
    args = parser.parse_args()
    if args.retire and not args.fenced:
        parser.error("Retirement requires independently verifying the exact consumer is fenced")
    redis = Redis(host="redis", decode_responses=True, socket_connect_timeout=3, socket_timeout=3)
    if args.retire:
        print(json.dumps({"retired": bool(redis.eval(RETIRE, 1, STREAM, GROUP, args.retire, 10000))}))
    else:
        print(json.dumps(snapshot(redis), sort_keys=True))


if __name__ == "__main__":
    main()
