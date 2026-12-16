// POSIX file I/O shared by the AZEX Linux decoder drivers.
#pragma once
#include <algorithm>
#include <cerrno>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <limits>
#include <stdexcept>
#include <string>
#include <vector>
#include <unistd.h>

namespace azex {
namespace fs = std::filesystem;
using Bytes = std::vector<std::uint8_t>;
constexpr std::size_t max_file_size = 512u * 1024u * 1024u;
inline void require(bool ok, const std::string &message) {
    if (!ok) throw std::runtime_error(message);
}
inline Bytes read_file(const fs::path &path) {
    require(fs::is_regular_file(path), "not a regular input file: " + path.string());
    const auto size = fs::file_size(path);
    require(size <= max_file_size, "input exceeds the 512 MiB decoder limit");
    std::ifstream stream(path, std::ios::binary);
    require(bool(stream), "cannot open input: " + path.string());
    Bytes data(static_cast<std::size_t>(size));
    if (size) stream.read(reinterpret_cast<char *>(data.data()), data.size());
    require(bool(stream), "cannot read complete input: " + path.string());
    return data;
}
inline bool same_path(const fs::path &a, const fs::path &b) {
    return fs::absolute(a).lexically_normal() == fs::absolute(b).lexically_normal() ||
        (fs::exists(a) && fs::exists(b) && fs::equivalent(a, b));
}
inline void write_file(const fs::path &input, const fs::path &output, const Bytes &data) {
    require(!same_path(input, output), "input and output must be different files");
    auto parent = output.parent_path();
    if (!parent.empty()) fs::create_directories(parent);
    auto pattern = output.string() + ".tmp.XXXXXX";
    std::vector<char> name(pattern.begin(), pattern.end());
    name.push_back(0);
    int fd = mkstemp(name.data());
    require(fd >= 0, "cannot create output temporary file: " + output.string());
    try {
        std::size_t done = 0;
        while (done < data.size()) {
            ssize_t count = ::write(fd, data.data() + done, data.size() - done);
            if (count < 0 && errno == EINTR) continue;
            require(count > 0, "cannot write output: " + output.string());
            done += static_cast<std::size_t>(count);
        }
        int rc = ::close(fd);
        fd = -1;
        require(rc == 0, "cannot close output: " + output.string());
        require(::rename(name.data(), output.c_str()) == 0,
                "cannot publish output: " + output.string());
    } catch (...) {
        if (fd >= 0) ::close(fd);
        ::unlink(name.data());
        throw;
    }
}
struct Reader {
    const Bytes &data;
    std::size_t pos;
    std::size_t end;
    std::size_t remaining() const { return end - pos; }
    std::uint8_t byte() {
        require(pos < end, "truncated bytecode/header");
        return data[pos++];
    }
    void skip(std::size_t n) {
        require(n <= remaining(), "truncated bytecode/header block");
        pos += n;
    }
    std::uint64_t uleb(unsigned bits = 32) {
        std::uint64_t result = 0;
        for (unsigned shift = 0; shift < bits; shift += 7) {
            unsigned b = byte();
            result |= std::uint64_t(b & 127) << shift;
            require(result < (std::uint64_t(1) << bits), "overflowing bytecode ULEB128");
            if (!(b & 128)) return result;
        }
        throw std::runtime_error("overlong bytecode ULEB128");
    }
    std::uint32_t be32() {
        std::uint32_t v = 0;
        for (unsigned i = 0; i < 4; ++i) v = (v << 8) | byte();
        return v;
    }
    std::uint64_t be64() {
        std::uint64_t hi = be32();
        return (hi << 32) | be32();
    }
    void cstring() {
        for (unsigned n = 0; n < 128; ++n) if (byte() == 0) return;
        throw std::runtime_error("overlong UnityFS version string");
    }
};
inline bool is_unityfs(const Bytes &data) {
    return data.size() >= 8 && std::memcmp(data.data(), "UnityFS\0", 8) == 0;
}
inline void validate_unityfs(const Bytes &data) {
    require(is_unityfs(data), "decoded output does not have UnityFS magic");
    Reader r{data, 8, data.size()};
    auto version = r.be32();
    require(version >= 6 && version <= 8, "unsupported UnityFS format version");
    r.cstring();
    r.cstring();
    auto file_size = r.be64();
    auto compressed = r.be32();
    auto uncompressed = r.be32();
    r.be32(); // Flags: block information may be stored at the end.
    require(file_size == data.size(), "UnityFS declared length differs from output length");
    require(compressed > 0 && compressed <= r.remaining(), "invalid UnityFS block-info size");
    require(uncompressed > 0 && uncompressed <= max_file_size, "invalid UnityFS block-info length");
}
}
