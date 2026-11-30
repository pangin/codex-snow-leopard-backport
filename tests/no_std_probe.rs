#![no_std]

#[no_mangle]
pub extern "C" fn codex_snow_leopard_probe(value: u32) -> u32 {
    value.wrapping_add(1)
}
