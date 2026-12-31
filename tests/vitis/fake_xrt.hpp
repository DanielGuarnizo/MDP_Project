// XRT as the two host programs use it, with a card behind it that has two kernels and simulates their control registers:
//   panda    ours: 32-bit addresses 4 bytes apart, end told by a bit that a read clears; it adds 1 to every float of buffer 0
//   kernel0  AutoSA's: 64-bit addresses 12 bytes apart, no new start before its end is acknowledged; it does the convolution
// The buffers lie above 4 GB in kernel0's banks and below in panda's. FAKE=late: a kernel never ends; FAKE=wrong: a wrong output.
#pragma once
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <map>
#include <memory>
#include <stdexcept>
#include <string>
#include <vector>
enum xclBOSyncDirection { XCL_BO_SYNC_BO_TO_DEVICE, XCL_BO_SYNC_BO_FROM_DEVICE };
namespace fake {
struct Buffer { std::vector<char> host, card; uint64_t address; int bank; };
inline std::map<uint64_t, std::shared_ptr<Buffer>> memory;
inline std::string loaded, mode = std::getenv("FAKE") ? std::getenv("FAKE") : "";
inline bool kernel_open = false;
inline float* at(uint64_t address) {
    for (auto& [first, b] : memory)
        if (address >= first && address < first + b->card.size()) return reinterpret_cast<float*>(b->card.data() + (address - first));
    throw std::runtime_error("the kernel reads an address that holds no buffer");
}
}
namespace xrt {
struct uuid { std::string name; };
struct xclbin {
    struct arg { size_t i, bytes; size_t get_offset() const { return bytes == 4 ? 0x10 + 4 * i : 0x10 + 12 * i; } size_t get_size() const { return bytes; }
                 size_t get_index() const { return i; } };
    struct kernel { std::string name; std::vector<arg> get_args() const { if (name == "kernel0") return {{0, 8}, {1, 8}, {2, 8}}; return {{0, 4}, {1, 4}}; } };
    std::string file;
    explicit xclbin(const std::string& f) : file(f) { if (!std::ifstream(f)) throw std::runtime_error("no such bitstream"); }
    kernel get_kernel(const std::string& n) const { return {n}; }
    uuid get_uuid() const { return {file}; }
};
struct device { explicit device(int = 0) {} uuid load_xclbin(const xclbin& x) { fake::loaded = x.file; return x.get_uuid(); } };
struct kernel {
    std::string name;
    kernel(const device&, const uuid& u, const std::string& n) : name(n) { if (u.name != fake::loaded) throw std::runtime_error("another bitstream is loaded"); fake::kernel_open = true; }
    ~kernel() { fake::kernel_open = false; }
    int group_id(int i) const { return name == "kernel0" ? 9 + i : i; }                       // 9: above 4 GB
};
struct bo {
    std::shared_ptr<fake::Buffer> b;
    bo(const device&, size_t bytes, int bank) : b(std::make_shared<fake::Buffer>()) {
        b->host.resize(bytes); b->card.resize(bytes); b->bank = bank; b->address = (static_cast<uint64_t>(bank) << 29) + 0x1000;
        if (fake::memory.count(b->address)) throw std::runtime_error("two buffers in one bank");
        fake::memory[b->address] = b;
    }
    uint64_t address() const { return b->address; }
    size_t size() const { return b->host.size(); }
    void write(const void* p) { std::memcpy(b->host.data(), p, size()); }
    void read(void* p) const { std::memcpy(p, b->host.data(), size()); }
    void sync(xclBOSyncDirection d) { if (d == XCL_BO_SYNC_BO_TO_DEVICE) b->card = b->host; else b->host = b->card; }
};
struct ip {
    std::string name; std::map<uint32_t, uint32_t> registers; int left = 0, runs = 0; bool ended = false, acknowledged = true; std::map<uint32_t, int> times;
    ip() = default;
    ip(const device&, const uuid&, const std::string& n) : name(n) { if (fake::kernel_open) throw std::runtime_error("the kernel is already open"); }
    void write_register(uint32_t offset, uint32_t data) {
        if (offset) { registers[offset] = data; return; }
        if (data & 16) acknowledged = true;
        if (!(data & 1)) return;
        if (left || (name == "kernel0" && !acknowledged)) throw std::runtime_error("started before its end was acknowledged");
        left = 5; acknowledged = false; ++runs;
        if (name == "panda") {
            fake::at(registers.at(0x14));
            float* x = fake::at(registers.at(0x10));
            if (++times[registers.at(0x10)] == 1 || fake::mode == "wrong") x[0] += 1;       // at each address once: the same again, whatever the number of runs
        } else {
            auto at = [&](uint32_t o) { return fake::at(registers.at(o) + (static_cast<uint64_t>(registers.at(o + 4)) << 32)); };
            float *in = at(0x10), *out = at(0x1c), *w = at(0x28); const int M = 2, C = 3, P = 4, Q = 5, K = 3;
            for (int p = 0; p < P; ++p) for (int q = 0; q < Q; ++q) for (int m = 0; m < M; ++m) {
                float a = fake::mode == "wrong" ? 1 : 0;
                for (int r = 0; r < K; ++r) for (int s = 0; s < K; ++s) for (int c = 0; c < C; ++c) a += in[((p + r) * (Q + K - 1) + q + s) * C + c] * w[((m * K + r) * K + s) * C + c];
                out[(p * Q + q) * M + m] = a;
            }
        }
    }
    uint32_t read_register(uint32_t offset) {
        if (offset) return registers[offset];
        if (left && fake::mode != "late" && --left == 0) return 2 | 4;             // done and idle, told once
        return left ? 1 : 4;
    }
};
}
