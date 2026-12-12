"""Temporary qualification-only hooks; delegates all operations unchanged."""
from functools import wraps
import json
import os
import socket
import time

active = False

def emit(stage, **fields):
    if active:
        print('REDIS_DIAG ' + json.dumps({'ns':time.monotonic_ns(),'pid':os.getpid(),'stage':stage,**fields}),flush=True)

def wrap(owner, name, stage, result_field=None):
    original = getattr(owner, name)
    @wraps(original)
    def traced(*args, **kwargs):
        if not active:
            return original(*args, **kwargs)
        start = time.monotonic_ns()
        emit(stage+'-start')
        try:
            result = original(*args, **kwargs)
        except BaseException as error:
            emit(stage+'-end',ms=round((time.monotonic_ns()-start)/1e6,3),
                 error=type(error).__name__,errno=getattr(error,'errno',None))
            raise
        fields = {result_field:result} if result_field else {}
        emit(stage+'-end',ms=round((time.monotonic_ns()-start)/1e6,3),**fields)
        return result
    setattr(owner,name,traced)

def post_worker_init(worker):
    from redis.client import Redis
    from redis.connection import Connection, ConnectionPool
    from redis.retry import Retry
    from redis.backoff import ExponentialWithJitterBackoff
    print('REDIS_DIAG '+json.dumps({'ns':time.monotonic_ns(),'pid':os.getpid(),'stage':'worker-ready'}),flush=True)
    for owner,name,stage in (
        (socket,'getaddrinfo','dns'),(socket.socket,'connect','tcp'),
        (Connection,'_connect','redis-connect'),(Connection,'read_response','redis-read'),
        (ConnectionPool,'get_connection','pool-checkout'),(ConnectionPool,'release','pool-release'),
        (Retry,'call_with_retry','retry-call'),(Redis,'execute_command','redis-command'),
    ):
        wrap(owner,name,stage)
    wrap(ExponentialWithJitterBackoff,'compute','backoff','delay_seconds')

def pre_request(worker, req):
    global active
    active = req.method == 'POST'
    emit('http-arrival')

def post_request(worker,req,environ,resp):
    global active
    emit('http-response',status=str(resp.status).split(' ')[0])
    active = False
