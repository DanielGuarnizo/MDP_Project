// A kernel of the card, run through its control registers: the host writes the start bit, then reads the control register until the
// kernel says that it has ended, as often as the layer has strips. The addresses of the buffers stay in the registers from run to run:
// they are written when a buffer is made, and again only where a strip has another. A read takes 1.1 us, a write 0.36; a run started by XRT's own scheduler
// (xrt::run) costs the user 130 to 250 us more. Used by our host program and by AutoSA's (src/compare): both start the same way.
#pragma once
#include <chrono>
#include <cstdint>
#include <map>
#include <stdexcept>
#include <string>
#include <vector>

#include <xrt/xrt_bo.h>
#include <xrt/xrt_device.h>
#include <xrt/xrt_kernel.h>
#include <experimental/xrt_ip.h>
#include <experimental/xrt_xclbin.h>

class Kernel {
    // the control register, and its bits, as the kernels of Vitis have them
    static constexpr uint32_t CONTROL = 0, START = 1 << 0, DONE = 1 << 1, IDLE = 1 << 2, CONTINUE = 1 << 4;
    struct Argument { uint32_t offset; size_t bytes; int bank; uint64_t address, step; };

    xrt::device device_;
    std::vector<Argument> arguments_;
    xrt::ip registers_;
    std::map<uint32_t, uint32_t> written_;                 // what the address registers hold

    void write(uint32_t offset, uint32_t value) {
        const auto [held, first] = written_.try_emplace(offset, value);
        if (!first && held->second == value) return;
        registers_.write_register(offset, value);
        held->second = value;
    }

    // The part of start n of the argument's buffer.
    void place(const Argument& a, int n) {
        const uint64_t address = a.address + n * a.step;
        write(a.offset, static_cast<uint32_t>(address));
        if (a.bytes > 4) write(a.offset + 4, static_cast<uint32_t>(address >> 32));
    }

public:
    Kernel(const xrt::device& device, const xrt::xclbin& bitstream, const std::string& name) : device_(device) {
        {   // XRT tells the memory bank of each argument; its own object must be gone before the registers can be opened
            xrt::kernel k(device, bitstream.get_uuid(), name);
            for (const auto& a : bitstream.get_kernel(name).get_args())
                arguments_.push_back({static_cast<uint32_t>(a.get_offset()), a.get_size(), static_cast<int>(k.group_id(a.get_index())), 0, 0});
        }
        registers_ = xrt::ip(device, bitstream.get_uuid(), name);
        // XRT maps the registers at their first access, which takes a millisecond: a part of opening the kernel, not of its first run
        if (!(registers_.read_register(CONTROL) & IDLE)) throw std::runtime_error("the kernel " + name + " is not idle");
    }

    // A buffer for argument i, in the memory bank the argument is linked to. Every start finds its part so many bytes behind the one before.
    xrt::bo buffer(size_t i, size_t bytes, size_t step = 0) {
        xrt::bo b(device_, bytes, arguments_.at(i).bank);
        arguments_[i].address = b.address();
        arguments_[i].step = step;
        place(arguments_[i], 0);
        return b;
    }

    // One run, of so many starts -> its time in ms, from the first register written to the last end seen.
    double run(int limit_s, int starts = 1) {
        auto start = std::chrono::steady_clock::now();
        std::chrono::duration<double, std::milli> time{};
        for (int n = 0; n < starts; ++n) {
            for (const auto& a : arguments_) place(a, n);
            registers_.write_register(CONTROL, START);
            while (!(registers_.read_register(CONTROL) & DONE))
                if (std::chrono::steady_clock::now() - start > std::chrono::seconds(limit_s))
                    throw std::runtime_error("the kernel has not ended within " + std::to_string(limit_s) + " s");
            time = std::chrono::steady_clock::now() - start;
            registers_.write_register(CONTROL, CONTINUE);       // a kernel of Vitis HLS waits for it before its next start; ours ignores it
        }
        return time.count();
    }
};
