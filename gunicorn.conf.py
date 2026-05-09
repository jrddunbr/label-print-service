import os


bind = f"{os.getenv('HOST', '0.0.0.0')}:{os.getenv('PORT', '18763')}"
workers = 2
threads = 4
timeout = 60
graceful_timeout = 30
accesslog = "-"
errorlog = "-"
