"""count_frames' parse of ffprobe's nb_read_packets: a Resolve MOV's stream group prints the stream twice."""
from studio.engine import render as R


def test_a_plain_count_and_a_stream_group_count_parse_to_the_frames():
    assert R.parse_packet_count("69850\n") == 69850
    assert R.parse_packet_count("69850\r\n\r\n69850\r\n") == 69850
    assert R.parse_packet_count("1440,\n") == 1440


def test_nothing_readable_is_minus_one():
    assert R.parse_packet_count("") == -1
    assert R.parse_packet_count("N/A\n") == -1
