# 32-bit CUDA proxy

The Windows proxy forwards supported CUDA requests to `zluda64_server`. The
proxy and server must be built from the same revision.

## Optional allocation-range cache

Set `ZLUDA_32BIT_RANGE_CACHE=1` before starting the application to cache successful
`cuMemGetAddressRange_v2` replies in the proxy. The setting is read when the
server starts. Unset the variable (or set it to `0`) and restart the application
to disable the cache; it is disabled by default.

Repeated queries for pointers in a cached allocation return its server-reported
base and rounded size without an IPC round trip. The cache holds at most 256
ranges. It stores metadata only, not device allocations or translated pointers.

Allocation and module operations, local context changes, and unaudited requests
clear the cache conservatively. Reported server and serialization errors also
clear it. Cache access and IPC requests share the existing global mutex. Kernel launches, transfers, texture
operations and synchronization still reach the server. This relies on the
current server implementation answering range queries from its bridge allocator
without a GPU call; it is not a general cache for arbitrary CUDA drivers.

The cache removes repeated metadata requests. An application FPS or frame-time
improvement has not been established.

## Tests

On Windows, with the i686 MSVC target installed:

```sh
cargo test --locked -p zluda32 --target i686-pc-windows-msvc
```

The range data structure can also be tested without Windows or GPU dependencies:

```sh
rustc --edition=2021 --test zluda32/src/range_cache.rs -o range-cache-tests
./range-cache-tests
```

Tests cover range boundaries, capacity, overlapping and malformed replies,
error invalidation, address reuse, the IPC opcode invalidation policy, and client
dispatch with preloaded replies and Windows events (including cache-OFF, cache
hits and errors in all three IPC paths). They do not replace a same-build
cache-OFF/cache-ON comparison on a Windows/Proton
system with the matching proxy and server.
