import pytest


@pytest.fixture
def operational_report():
    stamp = (
        "% Dump  Report (Subset\t= flightStory_elements)\r\n"
        "% source\tfile :  " + r"\\my_server\new  folder\test-run.dat" + "\r\n"
        "% start   time : 08/12/2026\t15:32:41.152 927\r\n"
        "% step\t10.000 ms\r\n"
        "% slot time : 15:32:41.152 927\t-\t15:37:42.570 286\r\n"
    )
    entries = (
        "Subset: flightStory_elements", r"Source file: \\my_server\new  folder\test-run.dat",
        "Start time: 08/12/2026 15:32:41", "Step: 10ms",
        "Slot time: 15:32:41 - 15:37:42", "Duration: 05:01 minutes",
    )
    return stamp, entries
