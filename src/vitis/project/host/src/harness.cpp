// Runs the kernel on the card:   host_program <panda.xclbin> <accel_config.json> <input folder> <output folder>
//
// accel_config.json (src/vitis/package.py) names the kernel and its buffers, in the order of the kernel's arguments; for a layer in
// strips also the starts of the kernel in a run, and the bytes from one start's part of a buffer to the next. Each buffer is filled from
// <input>/<name>.bin and read back into <output>/<name>.bin after the first run. The kernel then runs REPEATS times more, and the
// memory must hold the same afterwards, or the program fails. src/card/run.py reads the [perf] lines and compares the outputs.
#include <algorithm>
#include <cstdio>
#include <filesystem>
#include <fstream>
#include <iterator>
#include <regex>
#include <stdexcept>
#include <string>
#include <vector>

#include "kernel.hpp"

constexpr int REPEATS = 9, LIMIT_S = 50;                   // less than src/card/run.py waits for this program

static std::string read_file(const std::string& path) {
    std::ifstream f(path, std::ios::binary);
    if (!f) throw std::runtime_error("cannot open " + path);
    return {std::istreambuf_iterator<char>(f), {}};
}

// What stands between the quotes that follow key in text.
static std::string quoted(const std::string& text, const std::string& key) {
    size_t i = text.find(key);
    if (i == std::string::npos) return "";
    i = text.find('"', i + key.size()) + 1;
    return text.substr(i, text.find('"', i) - i);
}

// The number that follows key in text, or `otherwise` if the text doesn't have the key.
static size_t number(const std::string& text, const std::string& key, size_t otherwise) {
    const size_t i = text.find(key);
    return i == std::string::npos ? otherwise : std::stoul(text.substr(text.find(':', i) + 1));
}

static std::vector<char> memory(xrt::bo& b) {
    std::vector<char> data(b.size());
    b.sync(XCL_BO_SYNC_BO_FROM_DEVICE);
    b.read(data.data());
    return data;
}

static int run(const std::string& xclbin, const std::string& config_file, const std::string& input, const std::string& output) {
    const std::string config = read_file(config_file), kernel_name = quoted(config, "\"kernel_name\"");
    const std::regex buffer("\"name\"\\s*:\\s*\"(\\w+)\"\\s*,\\s*\"size_bytes\"\\s*:\\s*(\\d+)");
    std::vector<std::string> names;
    std::vector<size_t> sizes, steps;
    const int starts = static_cast<int>(number(config, "\"starts\"", 1));
    for (std::sregex_iterator m(config.begin(), config.end(), buffer), end; m != end; ++m) {
        names.push_back((*m)[1]);
        sizes.push_back(std::stoul((*m)[2]));
        steps.push_back(number(config.substr(m->position(), config.find('}', m->position()) - m->position()), "\"start_bytes\"", 0));
    }
    if (kernel_name.empty() || names.empty()) throw std::runtime_error(config_file + " names no kernel or no buffers");

    xrt::device device(0);
    xrt::xclbin bitstream(xclbin);
    device.load_xclbin(bitstream);
    Kernel kernel(device, bitstream, kernel_name);
    std::vector<xrt::bo> buffers;
    for (size_t i = 0; i < names.size(); ++i) {
        std::string data = read_file(input + "/" + names[i] + ".bin");
        data.resize(sizes[i], 0);
        buffers.push_back(kernel.buffer(i, sizes[i], steps[i]));
        buffers[i].write(data.data());
        buffers[i].sync(XCL_BO_SYNC_BO_TO_DEVICE);
    }

    const double time_ms = kernel.run(LIMIT_S, starts);
    std::filesystem::create_directories(output);
    std::vector<std::vector<char>> after;
    for (size_t i = 0; i < names.size(); ++i) {
        after.push_back(memory(buffers[i]));
        std::ofstream f(output + "/" + names[i] + ".bin", std::ios::binary);
        if (!f.write(after[i].data(), static_cast<std::streamsize>(after[i].size()))) throw std::runtime_error("cannot write " + output);
    }

    double sum = 0, shortest = 1e30;
    for (int n = 0; n < REPEATS; ++n) {
        const double ms = kernel.run(LIMIT_S, starts);
        sum += ms;
        shortest = std::min(shortest, ms);
    }
    for (size_t i = 0; i < names.size(); ++i)
        if (memory(buffers[i]) != after[i]) throw std::runtime_error(names[i] + " differs after the repeated runs");

    // the clock the bitstream was built for: Vitis lowers it, without failing, when a path is too slow
    std::printf("[perf] Kernel execution   : %8.4f ms\n", time_ms);
    std::printf("[perf] Kernel repeated    : %8.4f ms (mean of %d, shortest %.4f)\n", sum / REPEATS, REPEATS, shortest);
    const std::string mhz = quoted(read_file(xclbin), "<clock port=\"DATA_CLK\" frequency=");
    if (!mhz.empty()) std::printf("[perf] DATA_CLK achieved  : %g MHz\n", std::stod(mhz));
    return 0;
}

int main(int argc, char* argv[]) {
    if (argc != 5) {
        std::fprintf(stderr, "usage: %s <xclbin> <accel_config.json> <input folder> <output folder>\n", argv[0]);
        return 2;
    }
    try {
        return run(argv[1], argv[2], argv[3], argv[4]);
    } catch (const std::exception& e) {
        std::fprintf(stderr, "ERROR: %s\n", e.what());
        return 1;
    }
}
