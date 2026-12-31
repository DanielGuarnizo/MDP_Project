// Runs AutoSA's accelerator on the card:   autosa_host <kernel0.xclbin> <M> <C> <P> <Q> <K> <runs>
//
// Its kernels are generated without --host-serialize, so the buffers have the layouts of AutoSA's kernel.c, in the order of its arguments:
// input [P+K-1][Q+K-1][C], output [P][Q][M], weights [M][K][K][C]. The data are small integers and quarters: every product and partial sum
// is exact in fp32, in any order. The output starts as NaN, so that a kernel that writes nothing fails. The start is our host program's.
#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <vector>

#include "../vitis/project/host/src/kernel.hpp"

constexpr int LIMIT_S = 50;                                // less than src/card/run.py waits for this program

static int run(const char* xclbin, const size_t M, const size_t C, const size_t P, const size_t Q, const size_t K, const int runs) {
    const size_t W = Q + K - 1;
    std::vector<float> in((P + K - 1) * W * C), weights(M * K * K * C), expected(P * Q * M), out(P * Q * M, std::nanf(""));
    std::srand(1);
    for (float& v : in) v = static_cast<float>(std::rand() % 9 - 4);
    for (float& v : weights) v = static_cast<float>(std::rand() % 9 - 4) / 4.0f;
    for (size_t p = 0; p < P; ++p)
        for (size_t q = 0; q < Q; ++q)
            for (size_t m = 0; m < M; ++m) {
                float sum = 0;
                for (size_t r = 0; r < K; ++r)
                    for (size_t s = 0; s < K; ++s)
                        for (size_t c = 0; c < C; ++c)
                            sum += in[((p + r) * W + q + s) * C + c] * weights[((m * K + r) * K + s) * C + c];
                expected[(p * Q + q) * M + m] = sum;
            }

    xrt::device device(0);
    xrt::xclbin bitstream{std::string(xclbin)};
    device.load_xclbin(bitstream);
    Kernel kernel(device, bitstream, "kernel0");
    xrt::bo input = kernel.buffer(0, in.size() * sizeof(float)), output = kernel.buffer(1, out.size() * sizeof(float)),
            weight = kernel.buffer(2, weights.size() * sizeof(float));
    input.write(in.data());
    output.write(out.data());
    weight.write(weights.data());
    for (xrt::bo* b : {&input, &output, &weight}) b->sync(XCL_BO_SYNC_BO_TO_DEVICE);

    size_t exact = 0;
    const auto check = [&] {
        output.sync(XCL_BO_SYNC_BO_FROM_DEVICE);
        output.read(out.data());
        exact = 0;
        for (size_t n = 0; n < out.size(); ++n) exact += out[n] == expected[n];
        return exact == out.size();
    };
    const double first = kernel.run(LIMIT_S);
    bool right = check();
    double sum = 0, shortest = 1e30;
    for (int n = 0; n < runs; ++n) {
        const double ms = kernel.run(LIMIT_S);
        sum += ms;
        shortest = std::min(shortest, ms);
    }
    right = check() && right;
    std::printf("RESULT: %s %zu/%zu\n", right ? "EXACT" : "WRONG", exact, out.size());
    std::printf("first run = %.4f ms\nrepeated = %.4f ms (mean of %d, shortest %.4f)\n", first, sum / runs, runs, shortest);
    return right ? 0 : 1;
}

int main(int argc, char* argv[]) {
    if (argc != 8) {
        std::fprintf(stderr, "usage: %s <xclbin> <M> <C> <P> <Q> <K> <runs>\n", argv[0]);
        return 2;
    }
    size_t v[6];
    for (int i = 0; i < 6; ++i) v[i] = std::strtoul(argv[i + 2], nullptr, 10);
    try {
        return run(argv[1], v[0], v[1], v[2], v[3], v[4], static_cast<int>(v[5]));
    } catch (const std::exception& e) {
        std::fprintf(stderr, "ERROR: %s\n", e.what());
        return 1;
    }
}
