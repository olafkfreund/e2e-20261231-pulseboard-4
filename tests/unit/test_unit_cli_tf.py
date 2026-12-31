# AC#14: Without --host, the service accepts connections on 127.0.0.1 only.
# parse_args must default to host 127.0.0.1, port 8000 and db pulseboard.db.

from pulseboard.__main__ import parse_args


def test_parse_args_no_arguments_host_defaults_to_loopback():
    args = parse_args([])
    assert args.host == "127.0.0.1"


def test_parse_args_no_arguments_port_defaults_to_8000():
    args = parse_args([])
    assert args.port == 8000


def test_parse_args_no_arguments_db_defaults_to_pulseboard_db():
    args = parse_args([])
    assert args.db == "pulseboard.db"
