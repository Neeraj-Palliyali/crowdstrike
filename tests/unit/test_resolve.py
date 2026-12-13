import asyncio
import socket

import pytest

from app.scanner.resolve import ResolveError, resolve_ipv4


def stub(result=None, exc=None, delay=0.0):
    async def gai(host, port, **kwargs):
        assert kwargs["family"] == socket.AF_INET
        if delay:
            await asyncio.sleep(delay)
        if exc:
            raise exc
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 0)) for ip in result]

    return gai


async def test_multiple_a_records_are_deduped_and_sorted_numerically():
    ips = await resolve_ipv4("lb", 1, stub(["10.0.0.10", "10.0.0.9", "10.0.0.10"]))
    assert ips == ["10.0.0.9", "10.0.0.10"]  # numeric, not lexicographic


async def test_nxdomain_is_permanent():
    err = socket.gaierror(socket.EAI_NONAME, "Name or service not known")
    with pytest.raises(ResolveError, match="NXDOMAIN") as info:
        await resolve_ipv4("nope.internal", 1, stub(exc=err))
    assert info.value.permanent is True


async def test_temporary_failure_is_retryable():
    err = socket.gaierror(socket.EAI_AGAIN, "Temporary failure in name resolution")
    with pytest.raises(ResolveError) as info:
        await resolve_ipv4("flaky", 1, stub(exc=err))
    assert info.value.permanent is False


async def test_timeout_is_retryable():
    with pytest.raises(ResolveError, match="timed out") as info:
        await resolve_ipv4("slow", 0.05, stub(["10.0.0.1"], delay=1))
    assert info.value.permanent is False


async def test_real_resolver_localhost():
    assert "127.0.0.1" in await resolve_ipv4("localhost", 2)
