// Linux driver for jspzyhl/AzurLane5.1-bcDec; never executes loaded chunks.
#include "bc_framing.hpp"
#include "decoder_version.h"
#include <memory>
#include <set>
extern "C" {
#include "lua.h"
#include "lauxlib.h"
#include "luajit.h"
#include "lj_obj.h"
#include "lj_bcdump.h"
}
namespace {
using namespace azex;
using State = std::unique_ptr<lua_State, decltype(&lua_close)>;
State new_state() {
    State state(luaL_newstate(), lua_close);
    require(bool(state), "cannot allocate LuaJIT state");
    luaJIT_setmode(state.get(), 0, LUAJIT_MODE_ENGINE | LUAJIT_MODE_OFF);
    return state;
}
void load(lua_State *state, Bytes &data, const char *mode) {
    const int status = luaL_loadbufferx(state, reinterpret_cast<char *>(data.data()),
                                      data.size(), "@AZEX", mode);
    if (status != 0) {
        const char *message = lua_tostring(state, -1);
        throw std::runtime_error(message ? message : "LuaJIT loader failed");
    }
    require(lua_isfunction(state, -1), "LuaJIT loader did not return a function");
}
void verify(Bytes &data) {
    require(data.size() >= 6 && std::memcmp(data.data(), "\x1bLJ\x02", 4) == 0,
            "output does not have standard LuaJIT 2.1 magic/version");
    auto state = new_state();
    load(state.get(), data, "bV"); // V selects the standard reader in lj_load.c.
}
int writer(lua_State *, const void *p, size_t size, void *context) {
    try {
        auto &data = *static_cast<Bytes *>(context);
        require(size <= max_file_size - data.size(), "decoded bytecode exceeds the size limit");
        auto first = static_cast<const std::uint8_t *>(p);
        data.insert(data.end(), first, first + size);
        return 0;
    } catch (...) { return 1; }
}
void decode(const fs::path &input, const fs::path &output) {
    auto data = read_file(input);
    normalize_az51(data);
    auto state = new_state();
    load(state.get(), data, "b");
    auto fn = funcV(state->top - 1);
    require(isluafunc(fn), "AZ 5.1 loader returned a C function");
    Bytes decoded;
    const int status = lj_bcwrite(state.get(), funcproto(fn), writer, &decoded, 1);
    require(status == 0, "LuaJIT bytecode writer failed (status " + std::to_string(status) + ")");
    verify(decoded);
    write_file(input, output, decoded);
    std::cout << output.string() << '\n';
}
void usage() {
    std::cerr << "Usage: bcdec INPUT_FILE OUTPUT_FILE_OR_EXISTING_DIR\n"
                 "       bcdec INPUT_DIR OUTPUT_DIR\n"
                 "       bcdec INPUT_FILE_OR_DIR\n"
                 "       bcdec -o OUTPUT_FILE INPUT_FILE\n"
                 "       bcdec --verify STANDARD_LJ_FILE\n"
                 "       bcdec --version\n";
}
}
int main(int argc, char **argv) {
    try {
        if (argc == 2 && std::string(argv[1]) == "--version") {
            std::cout << "AZEX bcdec AZ5.1 " AZEX_BC_COMMIT " (ELF32 x86, FR1)\n";
            return 0;
        }
        if (argc == 2 && std::string(argv[1]) == "--help") { usage(); return 0; }
        if (argc == 3 && std::string(argv[1]) == "--verify") {
            auto data = azex::read_file(argv[2]);
            verify(data);
            std::cout << "valid standard LuaJIT 2.1 bytecode: " << argv[2] << '\n';
            return 0;
        }
        if (argc == 4 && std::string(argv[1]) == "-o") {
            decode(argv[3], argv[2]);
            return 0;
        }
        if (argc != 2 && argc != 3) { usage(); return 2; }
        if (argv[1][0] == '-') { usage(); return 2; }
        const fs::path input(argv[1]);
        const bool directory = fs::is_directory(input);
        if (!directory && argc == 3 && !fs::is_directory(fs::path(argv[2]))) {
            decode(input, fs::path(argv[2]));
            return 0;
        }
        fs::path output = argc == 3 ? fs::path(argv[2]) :
            (directory ? input : input.parent_path()) / "dec";
        std::vector<fs::path> files;
        if (directory) {
            for (const auto &entry : fs::directory_iterator(input))
                if (entry.is_regular_file()) files.push_back(entry.path());
        } else {
            require(fs::is_regular_file(input), "invalid input path: " + input.string());
            files.push_back(input);
        }
        require(!files.empty(), "input directory contains no regular files");
        std::sort(files.begin(), files.end());
        std::set<fs::path> targets;
        for (const auto &file : files)
            require(targets.insert(output / (file.stem().string() + ".lj")).second,
                    "input filenames would collide in the output directory");
        std::size_t failed = 0;
        for (const auto &file : files) {
            try { decode(file, output / (file.stem().string() + ".lj")); }
            catch (const std::exception &error) {
                ++failed;
                std::cerr << "bcdec: " << file.string() << ": " << error.what() << '\n';
            }
        }
        if (failed) std::cerr << "bcdec: " << failed << " of " << files.size() << " files failed\n";
        return failed ? 1 : 0;
    } catch (const std::exception &error) {
        std::cerr << "bcdec: " << error.what() << '\n';
        return 1;
    }
}
