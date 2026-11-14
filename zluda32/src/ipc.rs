use cuda_types::cuda::CUerror;
use rkyv::rancor::{Failure, Strategy};
use rkyv::{Archive, Deserialize, Portable, Serialize};
use std::env;
use std::num::NonZeroU32;
use std::os::windows::io::{AsHandle, AsRawHandle};
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use windows::core::Error;
use windows::Win32::Foundation::*;
use windows::Win32::System::Threading::*;
use zluda_server_common::{Opcode, Serializer};

pub(crate) struct Server {
    local: zluda_server_common::Endpoint,
    remote: zluda_server_common::Endpoint,
    _child: Child,
    arena: stumpalo::Arena,
    // Protected by GlobalState's mutex together with every IPC request.
    range_cache: crate::range_cache::RangeCache,
    range_cache_enabled: bool,
}

impl Server {
    pub unsafe fn start() -> Result<Self, Error> {
        let local = zluda_server_common::Endpoint::new()?;
        let remote = zluda_server_common::Endpoint::new()?;
        let spawn_server = |path: &PathBuf| {
            Command::new(path)
                .args([
                    &local.event_name,
                    &local.shared_memory.name,
                    &remote.event_name,
                    &remote.shared_memory.name,
                ])
                .stdin(Stdio::null())
                .stdout(Stdio::null())
                .stderr(Stdio::null())
                .current_dir(path.parent().unwrap())
                .spawn()
        };
        let mut primary_path = zluda_common::os::self_path().ok_or(Error::new(
            E_FAIL,
            "Could not get path to the executing module",
        ))?;
        primary_path.pop();
        if cfg!(debug_assertions) {
            primary_path.push("../../debug/zluda64_server.exe");
        } else {
            primary_path.push("../zluda64_server.exe");
        };
        let fallback_path = env::var("ZLUDA64_PATH").ok().map(PathBuf::from);
        let child = match (spawn_server(&primary_path), fallback_path) {
            (Ok(c), _) => c,
            (Err(_), Some(mut fallback_path)) => {
                fallback_path.push("zluda64_server.exe");
                spawn_server(&fallback_path)?
            }
            (Err(e), None) => return Err(e.into()),
        };
        zluda_windows::kill_child_on_process_exit(child.as_handle().as_raw_handle())?;
        read_git_version(&local)?;
        let arena = stumpalo::Arena::new();
        let range_cache_enabled = env::var("ZLUDA_32BIT_RANGE_CACHE").as_deref() == Ok("1");
        Ok(Server {
            local,
            remote,
            _child: child,
            arena,
            range_cache: Default::default(),
            range_cache_enabled,
        })
    }

    pub(crate) fn invalidate_ranges(&mut self) {
        self.range_cache.clear();
    }

    pub(crate) fn address_range(&mut self, pointer: u32) -> Result<(u32, u32), CUerror> {
        if self.range_cache_enabled {
            if let Some(reply) = self.range_cache.get(pointer) {
                return Ok(reply);
            }
        }
        let result = self
            .remote_call_zero_copy::<zluda_server_common::cuMemGetAddressRange_v2Out>(
                Opcode::cuMemGetAddressRange_v2,
                zluda_server_common::cuMemGetAddressRange_v2In {
                    dptr: pointer.into(),
                },
            )
            .map(|r| (r.pbase.to_native(), r.psize.to_native()));
        if self.range_cache_enabled {
            self.range_cache.record_reply(pointer, result)
        } else {
            result
        }
    }

    pub(crate) fn remote_call_zero_copy<Out: Portable + Clone>(
        &mut self,
        opcode: Opcode,
        data: impl for<'a, 'b> Serialize<Serializer<'a, 'b>>,
    ) -> Result<Out, CUerror> {
        if self.range_cache_enabled {
            prepare_range_cache(&mut self.range_cache, &opcode);
        }
        self.remote.shared_memory.write_header(opcode as u32);
        self.remote.shared_memory.write_body(&data);
        unsafe { SignalObjectAndWait(*self.remote.event, *self.local.event, INFINITE, false) };
        let return_value = self.local.shared_memory.read_header();
        match NonZeroU32::new(return_value) {
            None => Ok(()),
            Some(code) => {
                self.invalidate_ranges();
                Err(CUerror(code))
            }
        }?;
        Ok(self.local.shared_memory.read_body())
    }

    pub(crate) fn remote_call_framed_in<Out: Portable + Clone>(
        &mut self,
        opcode: Opcode,
        data: impl for<'a, 'b> Serialize<Serializer<'a, 'b>>,
    ) -> Result<Out, CUerror> {
        if self.range_cache_enabled {
            prepare_range_cache(&mut self.range_cache, &opcode);
        }
        let opcode = opcode as u32;
        self.remote.shared_memory.write_header(opcode);
        let old_shmem = self
            .remote
            .shared_memory
            .serialize_body(&mut self.arena, &data)
            .map_err(|error| {
                self.invalidate_ranges();
                error
            })?;
        if let Some(mut old_shmem) = old_shmem {
            self.remote.shared_memory.write_header(opcode);
            old_shmem.write_header(u32::MAX);
            old_shmem.write_buffer(self.remote.shared_memory.name.as_bytes());
        }
        unsafe { SignalObjectAndWait(*self.remote.event, *self.local.event, INFINITE, false) };
        let return_value = self.local.shared_memory.read_header();
        match NonZeroU32::new(return_value) {
            None => Ok(()),
            Some(code) => {
                self.invalidate_ranges();
                Err(CUerror(code))
            }
        }?;
        Ok(self.local.shared_memory.read_body())
    }

    pub(crate) fn remote_call_framed_out<Out: Archive>(
        &mut self,
        opcode: Opcode,
        data: impl for<'a, 'b> Serialize<Serializer<'a, 'b>>,
    ) -> Result<Out, CUerror>
    where
        <Out as Archive>::Archived: Deserialize<Out, Strategy<(), Failure>>,
    {
        if self.range_cache_enabled {
            prepare_range_cache(&mut self.range_cache, &opcode);
        }
        self.remote.shared_memory.write_header(opcode as u32);
        self.remote.shared_memory.write_body(&data);
        unsafe { SignalObjectAndWait(*self.remote.event, *self.local.event, INFINITE, false) };
        let mut return_value = self.local.shared_memory.read_header();
        if return_value == u32::MAX {
            let new_shmem_name = unsafe {
                String::from_utf8_unchecked(self.local.shared_memory.read_buffer().to_vec())
            };
            let new_shmem =
                unsafe { zluda_server_common::SharedMemory::open(new_shmem_name, None) }.map_err(
                    |_| {
                        self.invalidate_ranges();
                        CUerror::MAP_FAILED
                    },
                )?;
            self.local.shared_memory = new_shmem;
            return_value = self.local.shared_memory.read_header();
        }
        match NonZeroU32::new(return_value) {
            None => Ok(()),
            Some(code) => {
                self.invalidate_ranges();
                Err(CUerror(code))
            }
        }?;
        self.local
            .shared_memory
            .deserialize_body()
            .map_err(|error| {
                self.invalidate_ranges();
                error
            })
    }
}

fn read_git_version(local: &zluda_server_common::Endpoint) -> Result<(), Error> {
    unsafe { WaitForSingleObject(*local.event, INFINITE) };
    let opcode = local.shared_memory.read_header();
    if opcode != Opcode::Startup as u32 {
        return Err(Error::empty());
    }
    let git_sha = env!("VERGEN_GIT_SHA");
    let git_version = local.shared_memory.read_buffer();
    if git_version != git_sha.as_bytes() {
        return Err(Error::new(
            E_FAIL,
            "Git version mismatch between zluda and zluda64_server",
        ));
    }
    Ok(())
}

// The server answers range queries from its bridge allocation map without a GPU
// call. These operations cannot change that map. Everything else, including new
// opcodes, invalidates before dispatch, even if the operation subsequently fails.
fn prepare_range_cache(cache: &mut crate::range_cache::RangeCache, opcode: &Opcode) {
    if !matches!(
        opcode,
        Opcode::cuMemGetAddressRange_v2
            | Opcode::cuTexRefSetAddress_v2
            | Opcode::cuTexRefSetFlags
            | Opcode::cuTexRefSetFormat
            | Opcode::cuMemcpyHtoD_v2
            | Opcode::cuMemcpyHtoDAsync_v2
            | Opcode::cuMemcpyDtoHAsync_v2
            | Opcode::cuMemcpyDtoD_v2
            | Opcode::cuMemcpyDtoDAsync_v2
            | Opcode::cuMemsetD8_v2
            | Opcode::cuLaunchKernel
            | Opcode::cuCtxSynchronize
            | Opcode::cuEventRecord
            | Opcode::cuEventQuery
            | Opcode::cuEventSynchronize
            | Opcode::cuStreamQuery
    ) {
        cache.clear();
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::range_cache::RangeCache;

    #[test]
    fn allocation_module_and_control_requests_invalidate_before_dispatch() {
        for opcode in [
            Opcode::cuMemAlloc_v2,
            Opcode::cuMemFree_v2,
            Opcode::cuModuleLoadData,
            Opcode::cuModuleUnload,
            Opcode::cuModuleGetGlobal_v2,
            Opcode::cuCtxDetach,
            Opcode::cuInit,
            Opcode::System,
            Opcode::Startup,
        ] {
            let mut cache = RangeCache::default();
            cache.record_reply::<()>(256, Ok((256, 512))).unwrap();
            prepare_range_cache(&mut cache, &opcode);
            assert_eq!(cache.get(256), None);
            // A failed mutation must not restore the old lifetime's entry.
            assert_eq!(cache.record_reply(256, Err::<_, u32>(1)), Err(1));
            assert_eq!(cache.get(256), None);
        }
    }

    #[test]
    fn steady_state_requests_preserve_rounded_ranges() {
        let mut cache = RangeCache::default();
        cache.record_reply::<()>(300, Ok((256, 512))).unwrap();
        for opcode in [
            Opcode::cuMemGetAddressRange_v2,
            Opcode::cuTexRefSetAddress_v2,
            Opcode::cuTexRefSetFlags,
            Opcode::cuTexRefSetFormat,
            Opcode::cuMemcpyHtoD_v2,
            Opcode::cuMemcpyHtoDAsync_v2,
            Opcode::cuMemcpyDtoHAsync_v2,
            Opcode::cuMemcpyDtoD_v2,
            Opcode::cuMemcpyDtoDAsync_v2,
            Opcode::cuMemsetD8_v2,
            Opcode::cuLaunchKernel,
            Opcode::cuCtxSynchronize,
            Opcode::cuEventRecord,
            Opcode::cuEventQuery,
            Opcode::cuEventSynchronize,
            Opcode::cuStreamQuery,
        ] {
            prepare_range_cache(&mut cache, &opcode);
            assert_eq!(cache.get(767), Some((256, 512)));
            assert_eq!(cache.get(768), None);
        }
    }

    #[test]
    fn freeing_and_reusing_an_address_replaces_its_bounds() {
        let mut cache = RangeCache::default();
        cache.record_reply::<()>(256, Ok((256, 512))).unwrap();
        prepare_range_cache(&mut cache, &Opcode::cuMemFree_v2);
        assert_eq!(cache.get(600), None);
        prepare_range_cache(&mut cache, &Opcode::cuMemAlloc_v2);
        cache.record_reply::<()>(256, Ok((256, 256))).unwrap();
        prepare_range_cache(&mut cache, &Opcode::cuLaunchKernel);
        assert_eq!(cache.get(256), Some((256, 256)));
        assert_eq!(cache.get(600), None);
    }

    // Preload the next reply and signal the reply event. This exercises the real
    // client request paths without a GPU or a server process. The request event
    // tells us whether an IPC call occurred, including on an unexpected cache miss.
    fn test_server(enabled: bool) -> Server {
        let mut child = Command::new("cmd.exe")
            .args(["/C", "exit", "0"])
            .spawn()
            .unwrap();
        assert!(child.wait().unwrap().success());
        Server {
            local: unsafe { zluda_server_common::Endpoint::new().unwrap() },
            remote: unsafe { zluda_server_common::Endpoint::new().unwrap() },
            _child: child,
            arena: stumpalo::Arena::new(),
            range_cache: RangeCache::default(),
            range_cache_enabled: enabled,
        }
    }

    fn reply(server: &mut Server, status: u32, base: u32, size: u32) {
        server.local.shared_memory.write_header(status);
        server
            .local
            .shared_memory
            .write_body(&zluda_server_common::cuMemGetAddressRange_v2Out {
                pbase: base.into(),
                psize: size.into(),
            });
        unsafe {
            ResetEvent(*server.remote.event).unwrap();
            ResetEvent(*server.local.event).unwrap();
            SetEvent(*server.local.event).unwrap();
        }
    }

    fn assert_request(server: &Server, expected: bool) {
        let status = unsafe { WaitForSingleObject(*server.remote.event, 0) };
        assert_eq!(
            status,
            if expected {
                WAIT_OBJECT_0
            } else {
                WAIT_TIMEOUT
            }
        );
    }

    #[test]
    fn cache_hit_skips_ipc_and_disabled_cache_always_queries() {
        for enabled in [false, true] {
            let mut server = test_server(enabled);
            reply(&mut server, 0, 256, 512);
            assert_eq!(server.address_range(300), Ok((256, 512)));
            assert_request(&server, true);

            reply(&mut server, 0, 256, 512);
            assert_eq!(server.address_range(767), Ok((256, 512)));
            assert_request(&server, !enabled);

            reply(&mut server, CUerror::INVALID_VALUE.0.get(), 0, 0);
            assert_eq!(server.address_range(768), Err(CUerror::INVALID_VALUE));
            assert_request(&server, true);

            // The failed query invalidates even the formerly cached allocation.
            reply(&mut server, 0, 256, 512);
            assert_eq!(server.address_range(300), Ok((256, 512)));
            assert_request(&server, true);
        }
    }

    #[test]
    fn free_request_invalidates_before_address_reuse() {
        let mut server = test_server(true);
        reply(&mut server, 0, 256, 512);
        assert_eq!(server.address_range(300), Ok((256, 512)));
        reply(&mut server, 0, 0, 0);
        server
            .remote_call_zero_copy::<zluda_server_common::cuMemFree_v2Out>(
                Opcode::cuMemFree_v2,
                zluda_server_common::cuMemFree_v2In { dptr: 256.into() },
            )
            .unwrap();
        assert_request(&server, true);
        assert_eq!(server.range_cache.get(300), None);

        reply(&mut server, 0, 256, 256);
        assert_eq!(server.address_range(300), Ok((256, 256)));
        assert_request(&server, true);
        reply(&mut server, CUerror::INVALID_VALUE.0.get(), 0, 0);
        assert_eq!(server.address_range(600), Err(CUerror::INVALID_VALUE));
        assert_request(&server, true);
    }

    fn assert_failed_request_invalidates(call: impl FnOnce(&mut Server) -> Result<(), CUerror>) {
        let mut server = test_server(true);
        reply(&mut server, 0, 256, 512);
        assert_eq!(server.address_range(300), Ok((256, 512)));
        reply(&mut server, CUerror::INVALID_VALUE.0.get(), 0, 0);
        assert_eq!(call(&mut server), Err(CUerror::INVALID_VALUE));
        assert_request(&server, true);
        assert_eq!(server.range_cache.get(300), None);
    }

    #[test]
    fn all_ipc_paths_clear_cache_on_server_errors() {
        // These opcodes normally preserve ranges, so only error handling clears them.
        assert_failed_request_invalidates(|server| {
            server
                .remote_call_zero_copy::<zluda_server_common::cuCtxSynchronizeOut>(
                    Opcode::cuCtxSynchronize,
                    zluda_server_common::cuCtxSynchronizeIn {},
                )
                .map(|_| ())
        });
        assert_failed_request_invalidates(|server| {
            server
                .remote_call_framed_in::<zluda_server_common::cuMemcpyHtoD_v2Out>(
                    Opcode::cuMemcpyHtoD_v2,
                    zluda_server_common::cuMemcpyHtoD_v2In {
                        dst_device: 256.into(),
                        src_host: vec![1, 2, 3],
                    },
                )
                .map(|_| ())
        });
        assert_failed_request_invalidates(|server| {
            server
                .remote_call_framed_out::<zluda_server_common::cuMemcpyDtoHAsync_v2Out>(
                    Opcode::cuMemcpyDtoHAsync_v2,
                    zluda_server_common::cuMemcpyDtoHAsync_v2In {
                        src_device: 256.into(),
                        stream: 0.into(),
                        byte_count: 3.into(),
                    },
                )
                .map(|_| ())
        });
    }
}
