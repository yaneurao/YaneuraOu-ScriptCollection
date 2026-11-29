#pragma once

#include <array>
#include <cstddef>
#include <cstdint>
#include <filesystem>
#include <memory>
#include <mutex>
#include <optional>
#include <string>
#include <unordered_map>
#include <unordered_set>
#include <vector>

namespace bookminer {

inline constexpr const char* YaneuraOuBookHeaderV1 = "#YANEURAOU-DB2016 1.00";
inline constexpr int ValueMate = 32000;
inline constexpr int ValueEvalClamp = 30000;
inline constexpr int OldBookValueMate = 100000;
inline constexpr int OldBookMateThreshold = 99000;
inline constexpr std::size_t BookReadProgressInterval = 10000;
inline constexpr std::size_t BookWriteProgressInterval = 10000;
inline constexpr std::size_t YaneBinBookIndexRecordSize = 44;
inline constexpr std::size_t LsmMemtableFlushThreshold = 65536;

struct PackedSfen {
    std::array<std::uint8_t, 32> bytes{};

    friend bool operator==(const PackedSfen& lhs, const PackedSfen& rhs) noexcept
    {
        return lhs.bytes == rhs.bytes;
    }

    static PackedSfen from_sfen(const std::string& sfen);
    PackedSfen flipped() const;
    void flip();
};

struct PackedSfenHash {
    std::size_t operator()(const PackedSfen& key) const noexcept;
};

struct MoveInfo {
    std::uint16_t move16 = 0;
    std::int16_t eval = 0;
    std::uint16_t depth = 0;
};

struct PositionInfo {
    std::uint16_t ply = 0;
    std::vector<MoveInfo> moves;
};

struct BookEntry {
    PackedSfen key;
    PositionInfo position;
};

struct SearchLease {
    bool acquired = false;
    std::string sfen;
    std::string flipped_sfen;
    std::optional<PositionInfo> position;
};

enum class BookProgressKind {
    Checkpoint, // Cancellation check without a user-visible progress update.
    Start,
    Progress,
    Done,
};

using BookProgressCallback = void (*)(BookProgressKind kind, std::size_t current, std::optional<std::size_t> total, const std::filesystem::path& path, void* user);

class BookStore {
public:
    using Map = std::unordered_map<PackedSfen, PositionInfo, PackedSfenHash>;

    std::size_t size() const;
    std::uint64_t revision() const;
    bool empty() const;
    void clear();

    const PositionInfo* find_position(const std::string& sfen);
    const PositionInfo* find_position(const std::string& sfen) const;
    const PositionInfo* find_position(const PackedSfen& key) const;
    std::optional<PositionInfo> find_position_copy(const std::string& sfen) const;
    std::optional<PositionInfo> find_position_copy(const PackedSfen& key) const;
    // false: the store is busy; true: result contains the considered direct/flipped position, if any.
    bool try_find_considered_position(const PackedSfen& key, std::optional<PositionInfo>& result, bool* flipped = nullptr) const;
    // As above, but a position containing only missing moves is not playable.
    bool try_find_playable_position(const PackedSfen& key, std::optional<PositionInfo>& result, bool* flipped = nullptr) const;
    bool is_searching(const std::string& sfen, const std::string& flipped_sfen) const;
    SearchLease try_begin_search(const std::string& sfen, const std::string& flipped_sfen);
    void end_search(const SearchLease& lease);
    void update_position_ply(const std::string& sfen, std::uint16_t ply);
    bool update_position_ply(const PackedSfen& key, std::uint16_t ply);
    void merge_position(const std::string& sfen, std::uint16_t ply, const std::vector<MoveInfo>& moves);
    std::size_t count_save_positions(std::optional<int> ply_limit) const;
    std::vector<BookEntry> snapshot_entries() const;

    void load_yaneuraou_book(
        const std::filesystem::path& path,
        bool normalize_eval,
        BookProgressCallback progress,
        void* user);

    std::size_t save_yaneuraou_book(
        const std::filesystem::path& path,
        std::optional<int> ply_limit,
        BookProgressCallback progress,
        void* user) const;

private:
    using Entry = BookEntry;
    using Run = std::vector<Entry>;
    using RunPtr = std::shared_ptr<const Run>;

    const PositionInfo* find_position_locked(const PackedSfen& key) const;
    void flush_memtable_locked();
    void compact_runs_locked();
    std::size_t count_save_positions_locked(std::optional<int> ply_limit) const;
    std::vector<Entry> snapshot_save_entries_locked(std::optional<int> ply_limit, BookProgressCallback progress,
                                                     void* user, const std::filesystem::path& path) const;

    mutable std::mutex mutex_;
    std::size_t size_ = 0;
    std::uint64_t revision_ = 0;
    Map memtable_;
    std::vector<RunPtr> runs_;
    std::unordered_set<PackedSfen, PackedSfenHash> searching_;
};

class BookProbe {
public:
    virtual ~BookProbe() = default;
    virtual std::optional<PositionInfo> find_position_copy(const std::string& sfen) = 0;
};

std::uint16_t move16_from_usi(const std::string& usi);
bool is_board_move(std::uint16_t move16);
std::string move16_to_usi(std::uint16_t move16);
std::int16_t normalize_book_eval(int eval);
std::string trim_sfen(const std::string& sfen_with_optional_prefix_and_ply);
std::pair<std::string, int> trim_sfen_ply(const std::string& sfen_with_optional_prefix_and_ply);
// Reserve a unique temporary file next to path, preserving its extension.
std::filesystem::path temp_book_path(const std::filesystem::path& path);
void replace_book_file(const std::filesystem::path& source, const std::filesystem::path& destination);
bool is_yane_bin_book_path(const std::filesystem::path& path);
std::unique_ptr<BookProbe> open_book_probe(const std::filesystem::path& path, bool normalize_eval = false);

} // namespace bookminer
