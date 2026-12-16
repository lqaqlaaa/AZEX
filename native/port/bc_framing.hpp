// Bounded preflight of the actual AZ 5.1 wire format before the decompiled reader.
#pragma once
#include "cli_common.hpp"
namespace azex {
inline void table_constant(Reader &r, bool key = false) {
    auto type = r.uleb();
    require(!key || type != 0, "nil table key in AZ 5.1 bytecode");
    if (type >= 5) r.skip(type - 5);
    else if (type == 3) r.uleb();
    else if (type == 4) { r.uleb(); r.uleb(); }
}
inline bool validate_az51(const Bytes &data, bool allow_missing_footer = false) {
    require(data.size() >= 6 && std::memcmp(data.data(), "\x1bLJ\x02", 4) == 0,
            "input is not AZ 5.1 LuaJIT bytecode (expected 1b 4c 4a 02)");
    Reader dump{data, 4, data.size()};
    auto flags = dump.uleb();
    require((flags & ~7u) == 0, "AZ 5.1 requires known flags and 32-bit FR1 bytecode");
    if (!(flags & 2)) dump.skip(dump.uleb());
    std::size_t pending = 0;
    bool footer = false;
    while (true) {
        if (dump.remaining() == 0 && allow_missing_footer) break;
        auto length = dump.uleb();
        if (!length) { footer = true; break; }
        require(length <= dump.remaining(), "truncated AZ 5.1 prototype");
        Reader r{data, dump.pos, dump.pos + static_cast<std::size_t>(length)};
        dump.skip(length);
        unsigned frame = r.byte();
        unsigned protoflags = r.byte() ^ frame;
        unsigned params = r.byte() ^ protoflags;
        unsigned upvalues = r.byte() ^ params;
        require((protoflags & ~7u) == 0 && params <= frame, "invalid AZ 5.1 prototype header");
        auto numbers = r.uleb();
        auto constants = r.uleb();
        auto instructions = r.uleb();
        require(instructions > 0 && instructions <= r.remaining() / 4,
                "invalid AZ 5.1 instruction count");
        require(72 + 4 * (instructions + 1 + constants) + 8 * numbers + 2 * (upvalues + 1)
                <= max_file_size, "AZ 5.1 prototype exceeds the allocation limit");
        if (!(flags & 2)) require(r.uleb() == 0, "upstream AZ 5.1 reader does not support debug data");
        for (std::uint64_t i = 0; i < instructions; ++i) {
            require(r.remaining() >= 4, "truncated AZ 5.1 instruction");
            auto opcode = data[r.pos + ((flags & 1) ? 3 : 0)];
            require(opcode < 97, "unknown encrypted AZ 5.1 opcode");
            r.skip(4);
        }
        r.skip(2 * upvalues);
        require(numbers <= r.remaining(), "invalid AZ 5.1 number count");
        for (std::uint64_t i = 0; i < numbers; ++i) {
            auto low = r.uleb(33);
            if (low & 1) r.uleb();
        }
        require(constants <= r.remaining(), "invalid AZ 5.1 constant count");
        for (std::uint64_t i = 0; i < constants; ++i) {
            auto type = r.uleb();
            if (type >= 5) r.skip(type - 5);
            else if (type == 0) {
                require(pending > 0, "missing child prototype in AZ 5.1 bytecode");
                --pending;
            } else if (type == 1) {
                // The 5.1 table header stores hash count before array count.
                auto hash = r.uleb();
                auto array = r.uleb();
                require(array <= r.remaining() && hash <= r.remaining() / 2,
                        "invalid AZ 5.1 table size");
                for (std::uint64_t j = 0; j < array; ++j) table_constant(r);
                for (std::uint64_t j = 0; j < hash; ++j) {
                    table_constant(r, true);
                    table_constant(r);
                }
            } else {
                require(flags & 4, "FFI constant without the AZ 5.1 FFI flag");
                r.uleb(); r.uleb();
                if (type == 4) { r.uleb(); r.uleb(); }
            }
        }
        require(r.pos == r.end, "AZ 5.1 prototype length mismatch");
        ++pending;
    }
    require(dump.pos == dump.end && pending == 1, "invalid AZ 5.1 footer/prototype stack");
    return footer;
}
inline void normalize_az51(Bytes &data) {
    if (data.size() >= 4 && std::memcmp(data.data(), "\x1bLJ\x02", 4) == 0) {
        validate_az51(data);
        return;
    }
    require(data.size() <= max_file_size - 6, "raw AZ 5.1 input exceeds the size limit");
    // Current sharecfgdata contains only length-prefixed 5.1 prototypes.
    data.insert(data.begin(), {0x1b, 0x4c, 0x4a, 2, 2});
    if (!validate_az51(data, true)) data.push_back(0);
}
}
