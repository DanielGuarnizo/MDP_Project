// harness.cpp — generic XRT host for any Bambu/HACC accelerator
// Usage:
//   ./bambu_application <xclbin> <accel_config.json> <input_dir> <output_dir>
//
// accel_config.json format:
//   { "kernel_name": "panda",
//     "buffers": [
//       { "name":"dram_in_b0", "size_bytes":288, "direction":"input",  "group_id":0 },
//       { "name":"dram_out_b0","size_bytes":32,  "direction":"output", "group_id":4 }
//     ] }
//
// For every "input"/"inout" buffer:  reads <input_dir>/<name>.bin -> FPGA HBM
// For every "output"/"inout" buffer: FPGA HBM -> writes <output_dir>/<name>.bin
//
// [perf] lines printed at end: CPU->FPGA, kernel, FPGA->CPU times + estimated cycles
// The kernel then runs REPEATS times more, with nothing in between: their mean is freer of the host's own time than a
// single start. The memory must hold the same afterwards, or the program fails.

#include <algorithm>
#include <cassert>
#include <chrono>
#include <cstdio>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <iterator>
#include <stdexcept>
#include <string>
#include <vector>

#include <xrt/xrt_bo.h>
#include <xrt/xrt_device.h>
#include <xrt/xrt_kernel.h>

using hrc  = std::chrono::high_resolution_clock;
using ms_d = std::chrono::duration<double, std::milli>;
constexpr int REPEATS = 9;

namespace fs = std::filesystem;

// ──────────────────────────────────────────────────────────────────────────────
// Minimal JSON parser (handles only our fixed accel_config.json schema)
// ──────────────────────────────────────────────────────────────────────────────

struct BufferCfg {
    std::string name;
    size_t      size_bytes = 0;
    std::string direction;  // "input" | "output" | "inout"
    int         group_id   = 0;
    std::string axi_bundle;
};

struct ScalarCfg {
    std::string name;
    int         index = 0;      // kernel ARGUMENT index, same space as buffers
    long        value = 0;
};

struct AccelCfg {
    std::string            kernel_name;
    std::vector<ScalarCfg> scalars;
    std::vector<BufferCfg> buffers;
};

static std::string json_string(const std::string& src, const std::string& key) {
    auto k = src.find('"' + key + '"');
    if (k == std::string::npos) return "";
    auto c = src.find(':', k);
    auto q1 = src.find('"', c);
    auto q2 = src.find('"', q1 + 1);
    return src.substr(q1 + 1, q2 - q1 - 1);
}

static long json_long(const std::string& src, const std::string& key) {
    auto k = src.find('"' + key + '"');
    if (k == std::string::npos) return 0;
    auto c = src.find(':', k);
    auto v = src.find_first_not_of(" \t\n\r:", c);
    auto e = src.find_first_of(",}\n", v);
    return std::stol(src.substr(v, e - v));
}

static AccelCfg parse_config(const std::string& path) {
    std::ifstream f(path);
    if (!f) throw std::runtime_error("Cannot open: " + path);
    std::string src((std::istreambuf_iterator<char>(f)), {});

    AccelCfg cfg;
    cfg.kernel_name = json_string(src, "kernel_name");

    size_t pos = src.find('"', src.find("\"buffers\""));
    while (pos != std::string::npos) {
        pos = src.find('{', pos);
        if (pos == std::string::npos) break;
        size_t end = src.find('}', pos);
        std::string blk = src.substr(pos, end - pos + 1);
        pos = end + 1;

        BufferCfg bc;
        bc.name       = json_string(blk, "name");
        bc.size_bytes = static_cast<size_t>(json_long(blk, "size_bytes"));
        bc.direction  = json_string(blk, "direction");
        bc.group_id   = static_cast<int>(json_long(blk, "group_id"));
        bc.axi_bundle = json_string(blk, "axi_bundle");
        if (!bc.name.empty()) cfg.buffers.push_back(bc);

        size_t next_obj = src.find('{', pos);
        size_t arr_end  = src.find(']', pos);
        if (next_obj == std::string::npos || next_obj > arr_end) break;
    }

    // Scalars. This kernel takes 13 of them (dims and pass counts) alongside its
    // 3 buffers; without them every dimension is zero and the kernel computes
    // nothing while still reporting success.
    size_t sp = src.find("\"scalars\"");
    if (sp != std::string::npos) {
        size_t s_arr_end = src.find(']', sp);
        size_t q = sp;
        while (true) {
            q = src.find('{', q);
            if (q == std::string::npos || q > s_arr_end) break;
            size_t e = src.find('}', q);
            std::string blk = src.substr(q, e - q + 1);
            q = e + 1;
            ScalarCfg sc;
            sc.name  = json_string(blk, "name");
            sc.index = static_cast<int>(json_long(blk, "index"));
            sc.value = json_long(blk, "value");
            if (!sc.name.empty()) cfg.scalars.push_back(sc);
        }
    }
    return cfg;
}

// ──────────────────────────────────────────────────────────────────────────────
// I/O helpers
// ──────────────────────────────────────────────────────────────────────────────

static std::vector<char> read_bin(const std::string& path, size_t expected) {
    std::ifstream f(path, std::ios::binary);
    if (!f) throw std::runtime_error("Cannot open: " + path);
    std::vector<char> buf(expected, 0);
    f.read(buf.data(), static_cast<std::streamsize>(expected));
    std::cout << "    read " << f.gcount() << " / " << expected << " B  <- " << path << "\n";
    return buf;
}

static void write_bin(const std::string& path, const char* data, size_t n) {
    std::ofstream f(path, std::ios::binary);
    if (!f) throw std::runtime_error("Cannot create: " + path);
    f.write(data, static_cast<std::streamsize>(n));
    std::cout << "    wrote " << n << " B  -> " << path << "\n";
}

// ──────────────────────────────────────────────────────────────────────────────
// Main
// ──────────────────────────────────────────────────────────────────────────────

// The kernel clock is NOT the requested frequency. Vitis emits
// AUTO-FREQ-SCALING-04 and silently downscales when paths fail: every systolic
// build so far requested 200 MHz and got 110-112 MHz. Reporting cycles against a
// hardcoded constant overstated them by 2.7x, so read DATA_CLK out of the xclbin
// we are about to load -- the only authoritative source at runtime.
static double data_clk_mhz(const std::string& xclbin_path) {
    std::ifstream f(xclbin_path, std::ios::binary);
    if (!f) return 0.0;
    std::string blob((std::istreambuf_iterator<char>(f)), std::istreambuf_iterator<char>());
    const std::string key = "<clock port=\"DATA_CLK\" frequency=\"";
    size_t i = blob.find(key);
    if (i == std::string::npos) return 0.0;
    i += key.size();
    size_t j = blob.find("MHz", i);
    if (j == std::string::npos) return 0.0;
    try { return std::stod(blob.substr(i, j - i)); } catch (...) { return 0.0; }
}

int main(int argc, char* argv[]) {
    if (argc < 5) {
        std::cerr << "Usage: " << argv[0]
                  << " <xclbin> <accel_config.json> <input_dir> <output_dir>\n";
        return 1;
    }

    const std::string xclbin  = argv[1];
    const std::string cfgpath = argv[2];
    const std::string in_dir  = argv[3];
    const std::string out_dir = argv[4];

    fs::create_directories(out_dir);

    // 1. Parse config
    std::cout << "[1] Config: " << cfgpath << "\n";
    AccelCfg cfg = parse_config(cfgpath);
    std::cout << "    kernel=" << cfg.kernel_name
              << "  buffers=" << cfg.buffers.size() << "\n";

    for (const auto& bc : cfg.buffers) {
        if (bc.size_bytes == 0)
            throw std::runtime_error(
                "Buffer '" + bc.name + "' has size_bytes=0 in config. "
                "Re-run generator on a top_level.v that has --tb-param-size comments.");
    }

    // 2. Open FPGA
    std::cout << "[2] Opening device 0\n";
    auto device = xrt::device(0);
    auto uuid   = device.load_xclbin(xclbin);
    auto krnl   = xrt::kernel(device, uuid, cfg.kernel_name, xrt::kernel::cu_access_mode::exclusive);

    // 3. Allocate buffers
    std::cout << "[3] Allocating " << cfg.buffers.size() << " buffers\n";
    std::vector<xrt::bo> bos;
    bos.reserve(cfg.buffers.size());
    for (const auto& bc : cfg.buffers) {
        bos.emplace_back(device, bc.size_bytes,
                         krnl.group_id(bc.group_id));
        std::cout << "    [" << bc.group_id << "] " << bc.name
                  << "  " << bc.size_bytes << " B  (" << bc.direction << ")\n";
    }

    // 4. Transfer inputs CPU → FPGA HBM
    std::cout << "[4] CPU -> FPGA\n";
    auto t_h2f_start = hrc::now();
    for (size_t i = 0; i < cfg.buffers.size(); ++i) {
        const auto& bc = cfg.buffers[i];
        if (bc.direction == "input" || bc.direction == "inout") {
            auto data = read_bin(in_dir + "/" + bc.name + ".bin", bc.size_bytes);
            bos[i].write(data.data());
            bos[i].sync(XCL_BO_SYNC_BO_TO_DEVICE);
        }
    }
    auto t_kernel_start = hrc::now();

    // 5. Run kernel
    std::cout << "[5] Running kernel '" << cfg.kernel_name << "'\n";
    xrt::run run(krnl);
    for (size_t i = 0; i < cfg.buffers.size(); ++i)
        run.set_arg(cfg.buffers[i].group_id, bos[i]);
    for (const auto& sc : cfg.scalars) {
        run.set_arg(sc.index, static_cast<uint32_t>(sc.value));
        std::cout << "    scalar[" << sc.index << "] " << sc.name
                  << " = " << sc.value << "\n";
    }
    run.start();
    run.wait();
    auto t_kernel_end = hrc::now();
    std::cout << "[6] Kernel done\n";

    // 6. Transfer outputs FPGA HBM → CPU
    std::cout << "[7] FPGA -> CPU\n";
    std::vector<std::vector<char>> after(cfg.buffers.size());
    for (size_t i = 0; i < cfg.buffers.size(); ++i) {
        const auto& bc = cfg.buffers[i];
        if (bc.direction == "output" || bc.direction == "inout") {
            bos[i].sync(XCL_BO_SYNC_BO_FROM_DEVICE);
            std::vector<char> out(bc.size_bytes);
            bos[i].read(out.data());
            write_bin(out_dir + "/" + bc.name + ".bin", out.data(), bc.size_bytes);
            after[i] = std::move(out);
        }
    }
    auto t_f2h_end = hrc::now();

    std::cout << "[8] Done. Running " << REPEATS << " times more\n";
    double again_ms = 0, best_ms = 1e30;
    for (int n = 0; n < REPEATS; ++n) {
        auto t = hrc::now();
        run.start();
        run.wait();
        double ms = ms_d(hrc::now() - t).count();
        again_ms += ms / REPEATS;
        best_ms = std::min(best_ms, ms);
    }
    for (size_t i = 0; i < cfg.buffers.size(); ++i) {
        if (after[i].empty()) continue;
        std::vector<char> now(after[i].size());
        bos[i].sync(XCL_BO_SYNC_BO_FROM_DEVICE);
        bos[i].read(now.data());
        if (now != after[i]) {
            std::cerr << "ERROR: " << cfg.buffers[i].name << " differs after the repeated runs\n";
            return 1;
        }
    }

    // Performance summary
    double h2f_ms   = ms_d(t_kernel_start - t_h2f_start).count();
    double kern_ms  = ms_d(t_kernel_end   - t_kernel_start).count();
    double f2h_ms   = ms_d(t_f2h_end      - t_kernel_end).count();
    double total_ms = ms_d(t_f2h_end      - t_h2f_start).count();
    double fmhz = data_clk_mhz(xclbin);
    std::printf("\n[perf] CPU->FPGA transfer : %8.3f ms\n", h2f_ms);
    std::printf("[perf] Kernel execution   : %8.3f ms\n", kern_ms);
    std::printf("[perf] Kernel repeated    : %8.4f ms (mean of %d, shortest %.4f)\n", again_ms, REPEATS, best_ms);
    std::printf("[perf] FPGA->CPU transfer : %8.3f ms\n", f2h_ms);
    std::printf("[perf] Total (steps 4-7)  : %8.3f ms\n", total_ms);
    if (fmhz > 0.0) {
        std::printf("[perf] DATA_CLK achieved  : %8.3f MHz\n", fmhz);
        std::printf("[perf] Kernel cycles      : %lld  (@ %.1f MHz)\n",
                    static_cast<long long>(kern_ms * 1000.0 * fmhz), fmhz);
    } else {
        std::printf("[perf] DATA_CLK achieved  :  UNKNOWN - cycles not reported\n");
    }

    return 0;
}
