from flask import Flask, abort, render_template, request, make_response, g
from redis import Redis
from redis.exceptions import RedisError
import os
import socket
import secrets
import json
import logging

option_a = os.getenv('OPTION_A', "Cats")
option_b = os.getenv('OPTION_B', "Dogs")
hostname = socket.gethostname()

app = Flask(__name__)

gunicorn_error_logger = logging.getLogger('gunicorn.error')
app.logger.handlers.extend(gunicorn_error_logger.handlers)
app.logger.setLevel(logging.INFO)

def get_redis():
    if not hasattr(g, 'redis'):
        g.redis = Redis(host="redis", db=0, socket_timeout=5)
    return g.redis

@app.route("/", methods=['POST','GET'])
def hello():
    voter_id = request.cookies.get('voter_id')
    if not voter_id:
        voter_id = secrets.token_hex(16)

    vote = None

    if request.method == 'POST':
        redis = get_redis()
        vote = request.form.get('vote')
        if vote not in ('a', 'b') or len(voter_id.encode('utf-16-le')) > 510 or '\0' in voter_id:
            abort(400)
        app.logger.info('Received vote for %s', vote)
        data = json.dumps({'voter_id': voter_id, 'vote': vote})
        try:
            redis.xadd('votes-stream', {'payload': data})
        except RedisError:
            app.logger.warning('Vote acceptance could not be confirmed')
            abort(503)


    resp = make_response(render_template(
        'index.html',
        option_a=option_a,
        option_b=option_b,
        hostname=hostname,
        vote=vote,
    ))
    resp.set_cookie('voter_id', voter_id)
    return resp


if __name__ == "__main__":
    app.run(host='0.0.0.0', port=80, threaded=True)
