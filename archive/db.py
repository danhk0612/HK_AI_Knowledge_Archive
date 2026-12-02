import psycopg
from psycopg.rows import dict_row


RECEIVER_LOCK = 897666
ANALYSIS_LOCK = 897667


def connect():
    return psycopg.connect(connect_timeout=5, row_factory=dict_row)
