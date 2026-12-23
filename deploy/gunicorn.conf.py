"""gunicorn -c deploy/gunicorn.conf.py config.wsgi:application"""
import os

# Loopback only: nginx is the one way in. Not a socket file, because Django trusts the proxy by its address.
bind = os.environ.get("GUNICORN_BIND", "127.0.0.1:8000")
workers = int(os.environ.get("GUNICORN_WORKERS", "3"))
timeout = 30
control_socket_disable = True
max_requests, max_requests_jitter = 1000, 100
accesslog = errorlog = "-"
access_log_format = '%(p)s %({x-forwarded-for}i)s "%(m)s %(U)s" %(s)s %(M)sms'  # no query strings
