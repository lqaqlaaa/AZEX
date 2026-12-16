// Linux driver for jspzyhl/AzurLane5.0-uabDec (outer envelope, shared by 5.1).
#include "cli_common.hpp"
#include "decoder_version.h"
#include "AssetDecoder.h"
#include <cstddef>
#include <memory>
static_assert(sizeof(void *) == 4 && sizeof(size_t) == 4 && sizeof(int) == 4,
              "uabdec requires 32-bit x86 (-m32)");
static_assert(offsetof(Il2CppArray, max_length) == 12, "IL2CPP length ABI mismatch");
static_assert(offsetof(FByteArray, max_length) == 12, "byte-array length ABI mismatch");
static_assert(offsetof(FByteArray, m_Items) == 16, "IL2CPP array payload ABI mismatch");
#if !defined(__i386__) || __BYTE_ORDER__ != __ORDER_LITTLE_ENDIAN__
#error "uabdec requires little-endian 32-bit x86"
#endif
namespace {
using namespace azex;
void decode(const fs::path &input, const fs::path &output) {
    Bytes data = read_file(input);
    if (is_unityfs(data)) {
        validate_unityfs(data);
        write_file(input, output, data);
    } else {
        require(data.size() >= 12, "truncated outer envelope");
        Reader tail{data, data.size() - 4, data.size()};
        auto wrapper = tail.be32();
        require(wrapper <= data.size() - 12, "invalid outer-envelope wrapper length");
        auto decoded_size = data.size() - 4 - wrapper;
        require(decoded_size >= 8, "outer envelope has too little data");
        using Array = std::unique_ptr<FByteArray, decltype(&std::free)>;
        Array source(reinterpret_cast<FByteArray *>(NewSpecific(1, data.size())), std::free);
        std::memcpy(source->m_Items, data.data(), data.size());
        Array result(DigitalSea_Scipio(source.get()), std::free);
        require(bool(result) && result->max_length == static_cast<std::int32_t>(decoded_size),
                "outer decoder returned an invalid length");
        const auto first = reinterpret_cast<const std::uint8_t *>(result->m_Items);
        Bytes decoded(first, first + decoded_size);
        validate_unityfs(decoded);
        write_file(input, output, decoded);
    }
    std::cout << output.string() << '\n';
}
void usage() {
    std::cerr << "Usage: uabdec INPUT_FILE [OUTPUT_FILE]\n"
                 "       uabdec --verify UNITYFS_FILE\n"
                 "       uabdec --version\n";
}
}
int main(int argc, char **argv) {
    try {
        if (argc == 2 && std::string(argv[1]) == "--version") {
            std::cout << "AZEX uabdec outer5.0/5.1 " AZEX_UAB_COMMIT " (ELF32 x86)\n";
            return 0;
        }
        if (argc == 2 && std::string(argv[1]) == "--help") { usage(); return 0; }
        if (argc == 3 && std::string(argv[1]) == "--verify") {
            validate_unityfs(read_file(argv[2]));
            std::cout << "valid UnityFS header/length: " << argv[2] << '\n';
            return 0;
        }
        if ((argc != 2 && argc != 3) || argv[1][0] == '-') { usage(); return 2; }
        fs::path input(argv[1]);
        fs::path output = argc == 3 ? fs::path(argv[2]) : input.parent_path() /
            (input.stem().string() + "_dec" + input.extension().string());
        decode(input, output);
        return 0;
    } catch (const std::exception &error) {
        std::cerr << "uabdec: " << error.what() << '\n';
        return 1;
    }
}
