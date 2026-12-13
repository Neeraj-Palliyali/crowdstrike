from app.services.diff import ResultRow, diff_scans

QUICK = [22, 80, 443, 6379]
DEEP = [22, 80, 443, 6379, 8080, 9000]


def test_opened_closed_unchanged_by_ip():
    d = diff_scans(
        [ResultRow("10.0.0.5", "db-01", [22, 80, 443, 6379])],
        [ResultRow("10.0.0.5", "10.0.0.5", [22, 80])],
        QUICK,
        QUICK,
    )
    assert d["hosts"] == [
        {
            "ip": "10.0.0.5",
            "opened": [],
            "closed": [443, 6379],
            "unchanged": [22, 80],
            "from_targets": ["db-01"],
            "to_targets": ["10.0.0.5"],
        }
    ]


def test_hostname_moved_shows_as_only_in_from_and_to():
    d = diff_scans(
        [ResultRow("10.0.0.9", "db-01", [22])],
        [ResultRow("10.0.0.7", "db-01", [22])],
        QUICK,
        QUICK,
    )
    assert d["hosts"] == []
    assert d["only_in_from"] == [{"ip": "10.0.0.9", "targets": ["db-01"], "open_ports": [22]}]
    assert d["only_in_to"] == [{"ip": "10.0.0.7", "targets": ["db-01"], "open_ports": [22]}]


def test_duplicate_ip_within_a_scan_is_merged_as_union():
    d = diff_scans(
        [ResultRow("10.0.0.5", "db-01", [22]), ResultRow("10.0.0.5", "10.0.0.5", [80])],
        [ResultRow("10.0.0.5", "10.0.0.5", [22, 80])],
        QUICK,
        QUICK,
    )
    (h,) = d["hosts"]
    assert (h["opened"], h["closed"], h["unchanged"]) == ([], [], [22, 80])
    assert h["from_targets"] == ["10.0.0.5", "db-01"]


def test_quick_vs_deep_only_compares_the_overlap():
    d = diff_scans(
        [ResultRow("10.0.0.5", "t", [22])],
        [ResultRow("10.0.0.5", "t", [22, 8080, 9000])],  # 8080/9000 only scanned by deep
        QUICK,
        DEEP,
    )
    (h,) = d["hosts"]
    assert h["opened"] == []  # never report ports the quick scan didn't look at
    assert d["coverage"] == {"compared": 4, "only_in_from": 0, "only_in_to": 2}


def test_ip_filter_changed_only_and_numeric_ordering():
    from_rows = [
        ResultRow("10.0.0.10", "a", [22]),
        ResultRow("10.0.0.9", "b", [22]),
        ResultRow("10.0.0.2", "c", [22]),
    ]
    to_rows = [
        ResultRow("10.0.0.10", "a", [22, 80]),
        ResultRow("10.0.0.9", "b", [22]),
        ResultRow("10.0.0.2", "c", []),
    ]
    d = diff_scans(from_rows, to_rows, QUICK, QUICK)
    assert [h["ip"] for h in d["hosts"]] == ["10.0.0.2", "10.0.0.9", "10.0.0.10"]
    d = diff_scans(from_rows, to_rows, QUICK, QUICK, changed_only=True)
    assert [h["ip"] for h in d["hosts"]] == ["10.0.0.2", "10.0.0.10"]
    d = diff_scans(from_rows, to_rows, QUICK, QUICK, ip="10.0.0.9")
    assert [h["ip"] for h in d["hosts"]] == ["10.0.0.9"]
