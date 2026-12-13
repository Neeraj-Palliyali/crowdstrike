from app.config import Settings
from app.models import ScanProfile
from app.scanner.ports import INFRA_EXTRAS, profile_ports, ranked_ports

S = Settings()


def test_ranked_list_is_unique_and_in_range():
    ranked = ranked_ports()
    assert len(ranked) == len(set(ranked)) == 4259
    assert all(1 <= p <= 65535 for p in ranked)
    assert ranked[:5] == (80, 23, 443, 21, 22)  # nmap's well-known top 5


def test_quick_is_top_100_plus_infra_extras():
    quick = profile_ports(ScanProfile.quick, S)
    assert quick == sorted(set(quick))
    assert set(ranked_ports()[:100]) <= set(quick)
    assert set(INFRA_EXTRAS) <= set(quick)
    assert len(quick) == 114  # 100 ranked + 14 extras not already in the top 100


def test_deep_is_every_ranked_port_plus_extras():
    deep = profile_ports(ScanProfile.deep, S)
    assert len(deep) == 4266  # 4259 ranked + 7 extras nmap doesn't list at all
    assert set(profile_ports(ScanProfile.quick, S)) <= set(deep)


def test_profile_sizes_are_configurable():
    small = profile_ports(ScanProfile.quick, Settings(quick_top_n=10))
    assert set(ranked_ports()[:10]) <= set(small)
    assert len(small) == len(set(ranked_ports()[:10]) | set(INFRA_EXTRAS))
