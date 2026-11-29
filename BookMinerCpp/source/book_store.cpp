#include "book_store.h"
#include "sfen_position.h"

#include <algorithm>
#include <atomic>
#include <cerrno>
#include <charconv>
#include <cstring>
#include <fstream>
#include <limits>
#include <memory>
#include <sstream>
#include <stdexcept>
#include <system_error>

#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#else
#include <fcntl.h>
#include <unistd.h>
#endif

namespace bookminer {

void replace_book_file(const std::filesystem::path& source, const std::filesystem::path& destination)
{
#ifdef _WIN32
    if (!MoveFileExW(source.c_str(), destination.c_str(), MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH))
        throw std::system_error(static_cast<int>(GetLastError()), std::system_category(),
                                "failed to replace book file");
#else
    std::filesystem::rename(source, destination);
#endif
}

namespace {

constexpr std::uint16_t MoveNone = 0;

void validate_ybb_move16(std::uint16_t move)
{
    if (move == 0 || move == 129 || move == 258 || move == 387)
        return;
    const auto to = move & 0x7f;
    const auto from = (move >> 7) & 0x7f;
    const bool drop = (move & 0x4000) != 0;
    if (to >= 81 || (drop && ((move & 0x8000) != 0 || from < 1 || from > 7))
        || (!drop && (from >= 81 || from == to)))
        throw std::runtime_error("invalid ybb move: " + std::to_string(move));
}
constexpr std::array<char, 16> YaneBinBookMagic = {
    'Y', 'A', 'N', 'E', '-', 'B', 'I', 'N',
    'B', 'O', 'O', 'K', '-', 'V', '1', '\0',
};
constexpr std::uint64_t YaneBinBookFlagMoveDepth = 1;
constexpr std::uint64_t YaneBinBookKnownFlags = YaneBinBookFlagMoveDepth;
constexpr std::size_t YaneBinBookHeaderSize = 32;
constexpr std::size_t YaneBinBookMoveRecordSize = 4;
constexpr std::size_t YaneBinBookMoveDepthRecordSize = 6;

struct YaneBinBookHeader {
    std::uint64_t record_count = 0;
    std::uint64_t flags = 0;
};

struct YaneBinBookIndexEntry {
    PackedSfen key;
    std::uint64_t moves_offset = 0;
    std::uint16_t ply = 0;
    std::uint16_t move_count = 0;
};

std::vector<std::string> split_ws(const std::string& text)
{
    std::istringstream iss(text);
    std::vector<std::string> tokens;
    std::string token;
    while (iss >> token)
        tokens.push_back(token);
    return tokens;
}

std::vector<std::string> split_char(const std::string& text, char delimiter)
{
    std::vector<std::string> parts;
    std::string part;
    std::istringstream iss(text);
    while (std::getline(iss, part, delimiter))
        parts.push_back(part);
    return parts;
}

bool parse_int(const std::string& text, int& value)
{
    const char* first = text.data();
    const char* last = text.data() + text.size();
    auto [ptr, ec] = std::from_chars(first, last, value);
    return ec == std::errc{} && ptr == last;
}

bool starts_with(const std::string& text, const std::string& prefix)
{
    return text.size() >= prefix.size() && text.compare(0, prefix.size(), prefix) == 0;
}

void normalize_db_line(std::string& line)
{
    auto trim = [&] {
        const auto first = line.find_first_not_of(" \t\r");
        if (first == std::string::npos) { line.clear(); return; }
        const auto last = line.find_last_not_of(" \t\r");
        if (last + 1 < line.size()) line.erase(last + 1);
        if (first != 0) line.erase(0, first);
    };
    trim();
    if (line.size() >= 3 && static_cast<unsigned char>(line[0]) == 0xef
        && static_cast<unsigned char>(line[1]) == 0xbb && static_cast<unsigned char>(line[2]) == 0xbf)
    {
        line.erase(0, 3);
        trim();
    }
}

std::string join_tokens(const std::vector<std::string>& tokens)
{
    std::string out;
    for (const auto& token : tokens)
    {
        if (!out.empty())
            out += ' ';
        out += token;
    }
    return out;
}

struct ParsedMoveLine {
    std::uint16_t move16 = MoveNone;
    std::optional<std::int16_t> eval;
    std::uint16_t depth = 0;
};

bool is_unscored_eval(const std::string& text)
{
    return text.size() == 4
        && (text[0] == 'n' || text[0] == 'N')
        && (text[1] == 'o' || text[1] == 'O')
        && (text[2] == 'n' || text[2] == 'N')
        && (text[3] == 'e' || text[3] == 'E');
}

ParsedMoveLine parse_book_move_line(const std::string& line, bool normalize_eval)
{
    ParsedMoveLine parsed;
    std::string move_text;
    std::string eval_text;

    if (line.find(',') != std::string::npos)
    {
        auto parts = split_char(line, ',');
        if (parts.size() < 2)
            throw std::runtime_error("invalid comma move line: " + line);
        for (auto& part : parts)
            normalize_db_line(part);
        move_text = parts[0];
        eval_text = parts[1];
        if (parts.size() >= 3 && !is_unscored_eval(eval_text))
        {
            int depth = 0;
            if (!parse_int(parts[2], depth))
                throw std::runtime_error("invalid depth: " + parts[2]);
            if (depth >= 0)
                parsed.depth = static_cast<std::uint16_t>(std::min(depth, static_cast<int>(std::numeric_limits<std::uint16_t>::max())));
        }
    }
    else
    {
        const auto parts = split_ws(line);
        if (parts.size() < 3)
            throw std::runtime_error("invalid move line: " + line);
        move_text = parts[0];
        eval_text = parts[2];
        if (parts.size() >= 4 && !is_unscored_eval(eval_text))
        {
            int depth = 0;
            if (!parse_int(parts[3], depth))
                throw std::runtime_error("invalid depth: " + parts[3]);
            if (depth >= 0)
                parsed.depth = static_cast<std::uint16_t>(std::min(depth, static_cast<int>(std::numeric_limits<std::uint16_t>::max())));
        }
    }

    parsed.move16 = move16_from_usi(move_text);
    if (parsed.move16 == MoveNone && move_text != "none" && move_text != "None")
        throw std::runtime_error("invalid book move: " + move_text);

    if (is_unscored_eval(eval_text))
        return parsed;

    int eval = 0;
    if (!parse_int(eval_text, eval))
        throw std::runtime_error("invalid eval: " + eval_text);

    if (!normalize_eval && (eval < std::numeric_limits<std::int16_t>::min()
                            || eval > std::numeric_limits<std::int16_t>::max()))
        throw std::runtime_error("book evaluation out of int16 range: " + eval_text);
    parsed.eval = normalize_eval ? normalize_book_eval(eval) : static_cast<std::int16_t>(eval);
    return parsed;
}

void merge_book_move(std::vector<MoveInfo>& moves, MoveInfo move)
{
    const auto existing = std::find_if(moves.begin(), moves.end(), [&](const MoveInfo& item) {
        return item.move16 == move.move16;
    });
    if (existing == moves.end())
        moves.push_back(move);
    else
        *existing = move;
}

void report_progress(BookProgressCallback progress, void* user, BookProgressKind kind, std::size_t current, std::optional<std::size_t> total, const std::filesystem::path& path)
{
    if (progress)
        progress(kind, current, total, path, user);
}

bool is_split_bin_book_path(const std::filesystem::path& path)
{
    auto filename = path.filename().native();
    for (auto& ch : filename)
        if (ch >= 'A' && ch <= 'Z') ch += 'a' - 'A';
    return filename.ends_with(std::filesystem::path("-index.ybb").native())
        || filename.ends_with(std::filesystem::path("-moves.ybb").native());
}

void read_exact(std::istream& in, char* data, std::size_t size, const std::filesystem::path& path)
{
    in.read(data, static_cast<std::streamsize>(size));
    if (in.gcount() != static_cast<std::streamsize>(size))
        throw std::runtime_error("failed to read binary book: " + path.string());
}

void write_exact(std::ostream& out, const char* data, std::size_t size, const std::filesystem::path& path)
{
    out.write(data, static_cast<std::streamsize>(size));
    if (!out)
        throw std::runtime_error("failed to write binary book: " + path.string());
}

std::uint16_t read_u16_le(std::istream& in, const std::filesystem::path& path)
{
    std::array<unsigned char, 2> bytes{};
    read_exact(in, reinterpret_cast<char*>(bytes.data()), bytes.size(), path);
    return static_cast<std::uint16_t>(bytes[0] | (bytes[1] << 8));
}

std::uint64_t read_u64_le(std::istream& in, const std::filesystem::path& path)
{
    std::array<unsigned char, 8> bytes{};
    read_exact(in, reinterpret_cast<char*>(bytes.data()), bytes.size(), path);
    std::uint64_t value = 0;
    for (int i = 7; i >= 0; --i)
    {
        value <<= 8;
        value |= bytes[static_cast<std::size_t>(i)];
    }
    return value;
}

void write_u16_le(std::ostream& out, std::uint16_t value, const std::filesystem::path& path)
{
    const std::array<char, 2> bytes = {
        static_cast<char>(value & 0xff),
        static_cast<char>((value >> 8) & 0xff),
    };
    write_exact(out, bytes.data(), bytes.size(), path);
}

void write_i16_le(std::ostream& out, std::int16_t value, const std::filesystem::path& path)
{
    write_u16_le(out, static_cast<std::uint16_t>(value), path);
}

void write_u64_le(std::ostream& out, std::uint64_t value, const std::filesystem::path& path)
{
    std::array<char, 8> bytes{};
    for (std::size_t i = 0; i < bytes.size(); ++i)
    {
        bytes[i] = static_cast<char>(value & 0xff);
        value >>= 8;
    }
    write_exact(out, bytes.data(), bytes.size(), path);
}

YaneBinBookHeader read_ybb_header(std::istream& in, const std::filesystem::path& path)
{
    std::array<char, 16> magic{};
    read_exact(in, magic.data(), magic.size(), path);
    if (magic != YaneBinBookMagic)
        throw std::runtime_error("invalid ybb magic: " + path.string());
    YaneBinBookHeader header;
    header.record_count = read_u64_le(in, path);
    header.flags = read_u64_le(in, path);
    if (header.flags & ~YaneBinBookKnownFlags)
        throw std::runtime_error("unknown ybb flags: " + path.string());
    return header;
}

std::uint64_t checked_ybb_moves_base(std::uint64_t record_count, std::uint64_t file_size,
                                     const std::filesystem::path& path)
{
    if (file_size < YaneBinBookHeaderSize
        || record_count > (file_size - YaneBinBookHeaderSize) / YaneBinBookIndexRecordSize)
        throw std::runtime_error("invalid ybb file size: " + path.string());
    return YaneBinBookHeaderSize + record_count * YaneBinBookIndexRecordSize;
}

void write_ybb_header(std::ostream& out, std::uint64_t record_count, std::uint64_t flags, const std::filesystem::path& path)
{
    write_exact(out, YaneBinBookMagic.data(), YaneBinBookMagic.size(), path);
    write_u64_le(out, record_count, path);
    write_u64_le(out, flags, path);
}

YaneBinBookIndexEntry read_ybb_index_entry(std::istream& in, const std::filesystem::path& path)
{
    YaneBinBookIndexEntry entry;
    read_exact(in, reinterpret_cast<char*>(entry.key.bytes.data()), entry.key.bytes.size(), path);
    const auto header = static_cast<unsigned>(entry.key.bytes[0])
        | (static_cast<unsigned>(entry.key.bytes[1]) << 8);
    const auto black_king = (header >> 1) & 0x7f;
    const auto white_king = (header >> 8) & 0x7f;
    if (black_king >= 81 || white_king >= 81)
        throw std::runtime_error("packed sfen with a missing king is unsupported: " + path.string());
    if (black_king == white_king)
        throw std::runtime_error("invalid packed sfen: both kings occupy the same square: " + path.string());
    entry.moves_offset = read_u64_le(in, path);
    entry.ply = read_u16_le(in, path);
    entry.move_count = read_u16_le(in, path);
    return entry;
}

void write_ybb_index_entry(std::ostream& out, const YaneBinBookIndexEntry& entry, const std::filesystem::path& path)
{
    write_exact(out, reinterpret_cast<const char*>(entry.key.bytes.data()), entry.key.bytes.size(), path);
    write_u64_le(out, entry.moves_offset, path);
    write_u16_le(out, entry.ply, path);
    write_u16_le(out, entry.move_count, path);
}

std::uint64_t file_size_u64(const std::filesystem::path& path)
{
    const auto size = std::filesystem::file_size(path);
    return static_cast<std::uint64_t>(size);
}

bool packed_sfen_less(const PackedSfen& lhs, const PackedSfen& rhs)
{
    return lhs.bytes < rhs.bytes;
}

bool packed_sfen_equal(const PackedSfen& lhs, const PackedSfen& rhs)
{
    return lhs.bytes == rhs.bytes;
}

std::vector<BookEntry> make_sorted_run_from_map(const BookStore::Map& map,
    BookProgressCallback progress = nullptr, void* user = nullptr,
    const std::filesystem::path& path = {})
{
    std::vector<BookEntry> run;
    if (user != nullptr)
        report_progress(progress, user, BookProgressKind::Checkpoint, 0, std::nullopt, path);
    run.reserve(map.size());
    std::size_t copied = 0;
    for (const auto& [key, position] : map)
    {
        run.push_back(BookEntry{key, position});
        if (user != nullptr && ++copied % BookReadProgressInterval == 0)
            report_progress(progress, user, BookProgressKind::Checkpoint, copied, std::nullopt, path);
    }
    std::size_t comparisons = 0;
    std::sort(run.begin(), run.end(), [&](const BookEntry& lhs, const BookEntry& rhs) {
        if (user != nullptr && ++comparisons % 65536 == 0)
            report_progress(progress, user, BookProgressKind::Checkpoint, comparisons, std::nullopt, path);
        return packed_sfen_less(lhs.key, rhs.key);
    });
    return run;
}

std::size_t run_level(std::size_t size)
{
    std::size_t level = 0;
    std::size_t capacity = LsmMemtableFlushThreshold;
    size = std::max<std::size_t>(1, size);
    while (capacity < size && capacity <= std::numeric_limits<std::size_t>::max() / 2)
    {
        capacity *= 2;
        ++level;
    }
    return level;
}

std::vector<BookEntry> merge_sorted_runs(const std::vector<BookEntry>& older, const std::vector<BookEntry>& newer)
{
    std::vector<BookEntry> merged;
    merged.reserve(older.size() + newer.size());

    std::size_t older_index = 0;
    std::size_t newer_index = 0;
    while (older_index < older.size() || newer_index < newer.size())
    {
        if (older_index == older.size())
        {
            merged.push_back(newer[newer_index++]);
            continue;
        }
        if (newer_index == newer.size())
        {
            merged.push_back(older[older_index++]);
            continue;
        }

        const auto& older_entry = older[older_index];
        const auto& newer_entry = newer[newer_index];
        if (packed_sfen_less(older_entry.key, newer_entry.key))
        {
            merged.push_back(older_entry);
            ++older_index;
        }
        else if (packed_sfen_less(newer_entry.key, older_entry.key))
        {
            merged.push_back(newer_entry);
            ++newer_index;
        }
        else
        {
            merged.push_back(newer_entry);
            ++older_index;
            ++newer_index;
        }
    }

    return merged;
}

template <typename RunT>
auto find_entry_in_run(RunT& run, const PackedSfen& key)
{
    auto it = std::lower_bound(run.begin(), run.end(), key, [](const auto& entry, const PackedSfen& target) {
        return packed_sfen_less(entry.key, target);
    });
    if (it == run.end() || !packed_sfen_equal(it->key, key))
        return run.end();
    return it;
}

void sort_moves(std::vector<MoveInfo>& moves)
{
    if (moves.size() < 2)
        return;
    // A malformed or externally produced block may list one move twice.
    // Keep the latest occurrence, as when merging duplicate position blocks.
    std::size_t unique = 0;
    for (std::size_t i = 0; i < moves.size(); ++i)
    {
        const auto move = moves[i];
        const auto existing = std::find_if(moves.begin(), moves.begin() + unique,
            [&](const MoveInfo& other) { return other.move16 == move.move16; });
        if (existing == moves.begin() + unique)
            moves[unique++] = move;
        else
            *existing = move;
    }
    moves.resize(unique);
    std::stable_sort(moves.begin(), moves.end(), [](const MoveInfo& lhs, const MoveInfo& rhs) {
        return lhs.eval > rhs.eval;
    });
}

void sort_and_adjust_moves(std::vector<MoveInfo>& moves)
{
    sort_moves(moves);

    if (moves.size() >= 2 && moves[0].eval == moves[1].eval
        && moves[0].eval > std::numeric_limits<std::int16_t>::min())
    {
        const auto best_eval = moves[0].eval;
        for (std::size_t i = 1; i < moves.size(); ++i)
        {
            if (moves[i].eval != best_eval)
                break;
            --moves[i].eval;
        }
    }
}

} // namespace

std::size_t BookStore::size() const
{
    std::scoped_lock lock(mutex_);
    return size_;
}

std::uint64_t BookStore::revision() const
{
    std::scoped_lock lock(mutex_);
    return revision_;
}

bool BookStore::empty() const
{
    std::scoped_lock lock(mutex_);
    return size_ == 0;
}

void BookStore::clear()
{
    std::scoped_lock lock(mutex_);
    size_ = 0;
    revision_ = 0;
    memtable_.clear();
    runs_.clear();
    searching_.clear();
}

const PositionInfo* BookStore::find_position_locked(const PackedSfen& key) const
{
    if (auto it = memtable_.find(key); it != memtable_.end())
        return &it->second;

    for (auto run_it = runs_.rbegin(); run_it != runs_.rend(); ++run_it)
    {
        const auto& run = **run_it;
        auto entry_it = find_entry_in_run(run, key);
        if (entry_it != run.end())
            return &entry_it->position;
    }
    return nullptr;
}

void BookStore::flush_memtable_locked()
{
    if (memtable_.empty())
        return;

    runs_.push_back(std::make_shared<Run>(make_sorted_run_from_map(memtable_)));
    memtable_.clear();
    compact_runs_locked();
}

void BookStore::compact_runs_locked()
{
    while (true)
    {
        std::optional<std::size_t> first;
        std::optional<std::size_t> second;
        for (std::size_t i = 0; i < runs_.size(); ++i)
        {
            for (std::size_t j = i + 1; j < runs_.size(); ++j)
            {
                if (run_level(runs_[i]->size()) == run_level(runs_[j]->size()))
                {
                    first = i;
                    second = j;
                    break;
                }
            }
            if (first.has_value())
                break;
        }

        if (!first.has_value() || !second.has_value())
            return;

        auto merged = merge_sorted_runs(*runs_[*first], *runs_[*second]);
        runs_.erase(runs_.begin() + static_cast<std::ptrdiff_t>(*second));
        runs_.erase(runs_.begin() + static_cast<std::ptrdiff_t>(*first));
        runs_.push_back(std::make_shared<Run>(std::move(merged)));
    }
}

std::size_t BookStore::count_save_positions_locked(std::optional<int> ply_limit) const
{
    std::vector<RunPtr> runs = runs_;
    if (!memtable_.empty())
        runs.push_back(std::make_shared<Run>(make_sorted_run_from_map(memtable_)));

    struct Cursor {
        const Run* run = nullptr;
        std::size_t index = 0;
    };

    std::vector<Cursor> cursors;
    cursors.reserve(runs.size());
    for (const auto& run : runs)
        if (run != nullptr && !run->empty())
            cursors.push_back(Cursor{run.get(), 0});

    auto current_entry = [](const Cursor& cursor) -> const Entry& {
        return (*cursor.run)[cursor.index];
    };

    auto advance_filtered = [&](Cursor& cursor) {
        while (cursor.index < cursor.run->size())
        {
            const auto& position = current_entry(cursor).position;
            if (!position.moves.empty() && (!ply_limit.has_value() || position.ply <= *ply_limit))
                break;
            ++cursor.index;
        }
    };

    auto next_entry = [&]() -> const Entry* {
        for (auto& cursor : cursors)
            advance_filtered(cursor);

        std::optional<std::size_t> selected;
        for (std::size_t i = 0; i < cursors.size(); ++i)
        {
            if (cursors[i].index >= cursors[i].run->size())
                continue;
            if (!selected.has_value() || packed_sfen_less(current_entry(cursors[i]).key, current_entry(cursors[*selected]).key))
                selected = i;
        }
        if (!selected.has_value())
            return nullptr;

        const PackedSfen selected_key = current_entry(cursors[*selected]).key;
        std::size_t newest_same_key = *selected;
        for (std::size_t i = 0; i < cursors.size(); ++i)
        {
            if (cursors[i].index >= cursors[i].run->size())
                continue;
            if (packed_sfen_equal(current_entry(cursors[i]).key, selected_key))
                newest_same_key = i;
        }

        const Entry* result = &current_entry(cursors[newest_same_key]);
        for (auto& cursor : cursors)
        {
            if (cursor.index < cursor.run->size() && packed_sfen_equal(current_entry(cursor).key, selected_key))
                ++cursor.index;
        }
        return result;
    };

    std::size_t count = 0;
    while (next_entry() != nullptr)
    {
        ++count;
    }
    return count;
}

std::vector<BookStore::Entry> BookStore::snapshot_save_entries_locked(std::optional<int> ply_limit,
    BookProgressCallback progress, void* user, const std::filesystem::path& path) const
{
    Map latest;
    latest.reserve(size_);
    std::size_t checked = 0;
    auto checkpoint = [&] {
        if (user != nullptr && ++checked % BookWriteProgressInterval == 0)
            report_progress(progress, user, BookProgressKind::Progress, checked, std::nullopt, path);
    };
    for (const auto& run : runs_)
        for (const auto& entry : *run)
        {
            latest[entry.key] = entry.position;
            checkpoint();
        }
    for (const auto& [key, position] : memtable_)
    {
        latest[key] = position;
        checkpoint();
    }

    std::vector<Entry> entries;
    entries.reserve(latest.size());
    for (const auto& [key, position] : latest)
    {
        checkpoint();
        if (position.moves.empty())
            continue;
        if (ply_limit.has_value() && position.ply > *ply_limit)
            continue;
        entries.push_back(Entry{key, position});
    }
    return entries;
}

PackedSfen PackedSfen::from_sfen(const std::string& sfen)
{
    PackedSfen key;
    key.bytes = pack_sfen_bytes(sfen);
    return key;
}

PackedSfen PackedSfen::flipped() const
{
    PackedSfen key;
    key.bytes = flip_packed_sfen_bytes(bytes);
    return key;
}

void PackedSfen::flip()
{
    bytes = flip_packed_sfen_bytes(bytes);
}

std::size_t PackedSfenHash::operator()(const PackedSfen& key) const noexcept
{
    static_assert(sizeof(PackedSfen) % sizeof(std::size_t) == 0);

    std::size_t hash = 0;
    for (std::size_t i = 0; i < key.bytes.size(); i += sizeof(std::size_t))
    {
        std::size_t chunk = 0;
        std::memcpy(&chunk, key.bytes.data() + i, sizeof(std::size_t));
        hash ^= chunk;
    }
    return hash;
}

std::uint16_t move16_from_usi(const std::string& usi)
{
    return yaneuraou_move16_from_usi(usi);
}

bool is_board_move(std::uint16_t move16)
{
    static const auto none = move16_from_usi("none");
    static const auto null = move16_from_usi("null");
    static const auto resign = move16_from_usi("resign");
    static const auto win = move16_from_usi("win");
    return move16 != none && move16 != null && move16 != resign && move16 != win;
}

std::string move16_to_usi(std::uint16_t move16)
{
    return yaneuraou_move16_to_usi(move16);
}

std::int16_t normalize_book_eval(int eval)
{
    const std::int64_t abs_eval = eval < 0 ? -static_cast<std::int64_t>(eval) : eval;
    const int sign = eval < 0 ? -1 : 1;

    std::int64_t normalized = eval;
    if (abs_eval > OldBookMateThreshold)
    {
        const std::int64_t mate_distance = OldBookValueMate - abs_eval;
        normalized = sign * (ValueMate - mate_distance);
    }
    else if (abs_eval > ValueEvalClamp)
    {
        normalized = sign * ValueMate;
    }

    if (normalized > std::numeric_limits<std::int16_t>::max())
        return std::numeric_limits<std::int16_t>::max();
    if (normalized < std::numeric_limits<std::int16_t>::min())
        return std::numeric_limits<std::int16_t>::min();
    return static_cast<std::int16_t>(normalized);
}

std::pair<std::string, int> trim_sfen_ply(const std::string& sfen_with_optional_prefix_and_ply)
{
    auto tokens = split_ws(sfen_with_optional_prefix_and_ply);
    if (!tokens.empty() && tokens.front() == "sfen")
        tokens.erase(tokens.begin());

    int ply = 0;
    if (!tokens.empty())
    {
        int parsed = 0;
        if (parse_int(tokens.back(), parsed))
        {
            ply = parsed;
            tokens.pop_back();
        }
    }

    return {join_tokens(tokens), ply};
}

std::string trim_sfen(const std::string& sfen_with_optional_prefix_and_ply)
{
    return trim_sfen_ply(sfen_with_optional_prefix_and_ply).first;
}

std::filesystem::path temp_book_path(const std::filesystem::path& path)
{
    static std::atomic<std::uint64_t> sequence{0};
#ifdef _WIN32
    const auto process_id = static_cast<unsigned long>(GetCurrentProcessId());
#else
    const auto process_id = static_cast<unsigned long>(::getpid());
#endif
    for (int attempt = 0; attempt < 1024; ++attempt)
    {
        auto candidate = path.parent_path() / ("tmp-" + std::to_string(process_id) + "-"
            + std::to_string(sequence.fetch_add(1)) + "-");
        candidate += path.filename().native();
#ifdef _WIN32
        const HANDLE handle = CreateFileW(candidate.c_str(), GENERIC_WRITE, 0, nullptr, CREATE_NEW,
                                          FILE_ATTRIBUTE_NORMAL, nullptr);
        if (handle != INVALID_HANDLE_VALUE)
        {
            CloseHandle(handle);
            return candidate;
        }
        const auto error = GetLastError();
        if (error != ERROR_FILE_EXISTS && error != ERROR_ALREADY_EXISTS)
            throw std::system_error(static_cast<int>(error), std::system_category(), "failed to create temporary book");
#else
        const int fd = ::open(candidate.c_str(), O_CREAT | O_EXCL | O_WRONLY, 0666);
        if (fd >= 0)
        {
            ::close(fd);
            return candidate;
        }
        if (errno != EEXIST)
            throw std::system_error(errno, std::generic_category(), "failed to create temporary book");
#endif
    }
    throw std::runtime_error("could not allocate a unique temporary book path");
}

bool is_yane_bin_book_path(const std::filesystem::path& path)
{
    auto extension = path.extension().native();
    for (auto& ch : extension)
        if (ch >= 'A' && ch <= 'Z') ch += 'a' - 'A';
    return extension == std::filesystem::path(".ybb").native() && !is_split_bin_book_path(path);
}

void BookStore::load_yaneuraou_book(const std::filesystem::path& path, bool normalize_eval, BookProgressCallback progress, void* user)
{
    if (is_yane_bin_book_path(path))
    {
        std::ifstream index_in(path, std::ios::binary);
        if (!index_in)
            throw std::runtime_error("failed to open ybb book: " + path.string());
        std::ifstream moves_in(path, std::ios::binary);
        if (!moves_in)
            throw std::runtime_error("failed to open ybb book: " + path.string());

        const auto header = read_ybb_header(index_in, path);
        const std::uint64_t record_count = header.record_count;
        const std::uint64_t move_record_size = (header.flags & YaneBinBookFlagMoveDepth)
            ? YaneBinBookMoveDepthRecordSize
            : YaneBinBookMoveRecordSize;
        const std::uint64_t file_size = file_size_u64(path);
        const std::uint64_t moves_base = checked_ybb_moves_base(record_count, file_size, path);
        const std::uint64_t moves_size = file_size - moves_base;

        report_progress(progress, user, BookProgressKind::Start, 0, static_cast<std::size_t>(record_count), path);

        Run run;
        run.reserve(static_cast<std::size_t>(record_count));
        PackedSfen previous_key{};
        bool has_previous = false;
        for (std::uint64_t i = 0; i < record_count; ++i)
        {
            const auto entry = read_ybb_index_entry(index_in, path);
            if (has_previous && !(previous_key.bytes < entry.key.bytes))
                throw std::runtime_error("ybb index is not strictly sorted: " + path.string());
            previous_key = entry.key;
            has_previous = true;

            const std::uint64_t move_bytes = static_cast<std::uint64_t>(entry.move_count) * move_record_size;
            if (entry.moves_offset > moves_size || move_bytes > moves_size - entry.moves_offset)
                throw std::runtime_error("ybb moves offset is out of range: " + path.string());

            moves_in.seekg(static_cast<std::streamoff>(moves_base + entry.moves_offset));
            if (!moves_in)
                throw std::runtime_error("failed to seek ybb book: " + path.string());

            PositionInfo position;
            position.ply = entry.ply;
            position.moves.reserve(entry.move_count);
            for (std::uint16_t j = 0; j < entry.move_count; ++j)
            {
                MoveInfo move;
                move.move16 = read_u16_le(moves_in, path);
                validate_ybb_move16(move.move16);
                move.eval = static_cast<std::int16_t>(read_u16_le(moves_in, path));
                if (header.flags & YaneBinBookFlagMoveDepth)
                    move.depth = read_u16_le(moves_in, path);
                if (normalize_eval)
                    move.eval = normalize_book_eval(move.eval);
                position.moves.push_back(move);
            }

            sort_moves(position.moves);
            run.push_back(Entry{entry.key, std::move(position)});
            const auto done = static_cast<std::size_t>(i + 1);
            if (done % BookReadProgressInterval == 0)
                report_progress(progress, user, BookProgressKind::Progress, done, static_cast<std::size_t>(record_count), path);
        }

        if (user != nullptr)
            report_progress(progress, user, BookProgressKind::Progress, static_cast<std::size_t>(record_count), static_cast<std::size_t>(record_count), path);
        {
            std::scoped_lock lock(mutex_);
            size_ = run.size();
            revision_ = 0;
            memtable_.clear();
            runs_.clear();
            if (!run.empty())
                runs_.push_back(std::make_shared<Run>(std::move(run)));
            searching_.clear();
        }
        report_progress(progress, user, BookProgressKind::Done, static_cast<std::size_t>(record_count), static_cast<std::size_t>(record_count), path);
        return;
    }

    if (is_split_bin_book_path(path))
        throw std::runtime_error("split ybb is not supported. specify a single .ybb path: " + path.string());

    std::ifstream in(path);
    if (!in)
        throw std::runtime_error("failed to open book: " + path.string());

    std::optional<std::size_t> total;
    std::string current_sfen;
    int current_ply = 0;
    std::vector<MoveInfo> current_moves;
    std::size_t sfen_line_count = 0;
    Map loaded;

    report_progress(progress, user, BookProgressKind::Start, 0, total, path);

    auto append_position = [&]() {
        if (current_sfen.empty())
            return;

        if (!current_moves.empty())
        {
            const PackedSfen key = PackedSfen::from_sfen(current_sfen);
            auto& position = loaded[key];
            if (position.moves.empty())
            {
                position.ply = static_cast<std::uint16_t>(std::clamp(current_ply, 0, 65535));
                position.moves = std::move(current_moves);
            }
            else
            {
                position.ply = std::min(position.ply, static_cast<std::uint16_t>(std::clamp(current_ply, 0, 65535)));
                for (const auto& move : current_moves)
                    merge_book_move(position.moves, move);
            }
            sort_moves(position.moves);
        }

        current_sfen.clear();
        current_ply = 0;
        current_moves.clear();
    };

    std::string line;
    while (std::getline(in, line))
    {
        normalize_db_line(line);
        if (line.empty())
            continue;

        if (line.find(YaneuraOuBookHeaderV1) != std::string::npos)
            continue;

        if (starts_with(line, "//"))
            continue;
        if (starts_with(line, "#"))
        {
            const std::string marker = "# NOE:";
            if (starts_with(line, marker))
            {
                int parsed_total = 0;
                if (parse_int(line.substr(marker.size()), parsed_total) && parsed_total >= 0)
                {
                    total = static_cast<std::size_t>(parsed_total);
                    report_progress(progress, user, BookProgressKind::Start, 0, total, path);
                }
            }
            continue;
        }

        if (starts_with(line, "sfen "))
        {
            append_position();
            ++sfen_line_count;
            if (sfen_line_count % BookReadProgressInterval == 0)
                report_progress(progress, user, BookProgressKind::Progress, sfen_line_count, total, path);

            auto [sfen, ply] = trim_sfen_ply(line);
            current_sfen = std::move(sfen);
            current_ply = ply;
        }
        else
        {
            if (current_sfen.empty())
                throw std::runtime_error("book move before first sfen: " + line);
            const auto parsed = parse_book_move_line(line, normalize_eval);
            if (parsed.eval.has_value())
                current_moves.push_back(MoveInfo{parsed.move16, *parsed.eval, parsed.depth});
        }
    }

    if (in.bad())
        throw std::runtime_error("failed to read book: " + path.string());
    append_position();
    auto run = make_sorted_run_from_map(loaded, progress, user, path);
    if (user != nullptr)
        report_progress(progress, user, BookProgressKind::Progress, sfen_line_count, total, path);
    {
        std::scoped_lock lock(mutex_);
        size_ = run.size();
        revision_ = 0;
        memtable_.clear();
        runs_.clear();
        if (!run.empty())
            runs_.push_back(std::make_shared<Run>(std::move(run)));
        searching_.clear();
    }
    report_progress(progress, user, BookProgressKind::Done, sfen_line_count, total, path);
}

class YbbBookProbe final : public BookProbe {
public:
    explicit YbbBookProbe(const std::filesystem::path& path, bool normalize_eval)
        : path_(path),
          normalize_eval_(normalize_eval),
          file_(path, std::ios::binary)
    {
        if (!file_)
            throw std::runtime_error("failed to open ybb book: " + path.string());

        const auto header = read_ybb_header(file_, path_);
        record_count_ = header.record_count;
        flags_ = header.flags;
        move_record_size_ = (flags_ & YaneBinBookFlagMoveDepth)
            ? YaneBinBookMoveDepthRecordSize
            : YaneBinBookMoveRecordSize;
        const std::uint64_t file_size = file_size_u64(path_);
        moves_base_ = checked_ybb_moves_base(record_count_, file_size, path_);
        moves_size_ = file_size - moves_base_;
    }

    std::optional<PositionInfo> find_position_copy(const std::string& sfen) override
    {
        const PackedSfen target = PackedSfen::from_sfen(sfen);
        std::uint64_t lo = 0;
        std::uint64_t hi = record_count_;
        while (lo < hi)
        {
            const std::uint64_t mid = lo + (hi - lo) / 2;
            const auto entry = read_index_entry_at(mid);
            if (packed_sfen_less(entry.key, target))
                lo = mid + 1;
            else
                hi = mid;
        }

        if (lo >= record_count_)
            return std::nullopt;

        const auto entry = read_index_entry_at(lo);
        if (!packed_sfen_equal(entry.key, target))
            return std::nullopt;

        const std::uint64_t move_bytes = static_cast<std::uint64_t>(entry.move_count) * move_record_size_;
        if (entry.moves_offset > moves_size_ || move_bytes > moves_size_ - entry.moves_offset)
            throw std::runtime_error("ybb moves offset is out of range: " + path_.string());

        file_.seekg(static_cast<std::streamoff>(moves_base_ + entry.moves_offset));
        if (!file_)
            throw std::runtime_error("failed to seek ybb book: " + path_.string());

        PositionInfo position;
        position.ply = entry.ply;
        position.moves.reserve(entry.move_count);
        for (std::uint16_t i = 0; i < entry.move_count; ++i)
        {
            MoveInfo move;
            move.move16 = read_u16_le(file_, path_);
            validate_ybb_move16(move.move16);
            move.eval = static_cast<std::int16_t>(read_u16_le(file_, path_));
            if (flags_ & YaneBinBookFlagMoveDepth)
                move.depth = read_u16_le(file_, path_);
            if (normalize_eval_)
                move.eval = normalize_book_eval(move.eval);
            position.moves.push_back(move);
        }
        sort_moves(position.moves);
        return position;
    }

private:
    YaneBinBookIndexEntry read_index_entry_at(std::uint64_t index)
    {
        file_.seekg(static_cast<std::streamoff>(YaneBinBookHeaderSize + index * YaneBinBookIndexRecordSize));
        if (!file_)
            throw std::runtime_error("failed to seek ybb index: " + path_.string());
        return read_ybb_index_entry(file_, path_);
    }

    std::filesystem::path path_;
    bool normalize_eval_ = false;
    std::ifstream file_;
    std::uint64_t record_count_ = 0;
    std::uint64_t flags_ = 0;
    std::uint64_t move_record_size_ = 0;
    std::uint64_t moves_base_ = 0;
    std::uint64_t moves_size_ = 0;
};

class DbBookProbe final : public BookProbe {
public:
    explicit DbBookProbe(const std::filesystem::path& path, bool normalize_eval)
        : path_(path),
          normalize_eval_(normalize_eval),
          file_(path, std::ios::binary),
          size_(file_size_u64(path))
    {
        if (!file_)
            throw std::runtime_error("failed to open book: " + path.string());
    }

    std::optional<PositionInfo> find_position_copy(const std::string& sfen) override
    {
        const std::string target = trim_sfen(sfen);
        std::uint64_t lo = 0;
        std::uint64_t hi = size_;
        while (lo < hi)
        {
            const std::uint64_t mid = lo + (hi - lo) / 2;
            const auto entry = sfen_line_at_or_after(mid);
            if (!entry.has_value())
            {
                hi = mid;
                continue;
            }

            if (entry->key < target)
                lo = std::max(entry->next_pos, mid + 1);
            else
                hi = entry->pos < hi ? entry->pos : mid;
        }

        const auto entry = sfen_line_at_or_after(lo);
        if (!entry.has_value() || entry->key != target)
            return std::nullopt;

        PositionInfo position;
        position.ply = static_cast<std::uint16_t>(std::clamp(entry->ply, 0, 65535));
        read_moves_after(entry->next_pos, target, position);
        sort_moves(position.moves);
        return position;
    }

private:
    struct SfenLine {
        std::uint64_t pos = 0;
        std::uint64_t next_pos = 0;
        std::string key;
        int ply = 0;
    };

    static void strip_line_suffix(std::string& line)
    {
        normalize_db_line(line);
    }

    void seek_to_line_start(std::uint64_t offset)
    {
        offset = std::min(offset, size_);
        if (offset == 0)
        {
            file_.clear();
            file_.seekg(0);
            return;
        }

        file_.clear();
        file_.seekg(static_cast<std::streamoff>(offset - 1));
        char previous = '\0';
        file_.get(previous);
        if (previous != '\n')
        {
            std::string ignored;
            std::getline(file_, ignored);
        }
    }

    std::optional<SfenLine> sfen_line_at_or_after(std::uint64_t offset)
    {
        seek_to_line_start(offset);
        while (true)
        {
            const auto pos_stream = file_.tellg();
            if (pos_stream == std::streampos(-1))
                return std::nullopt;

            std::string line;
            if (!std::getline(file_, line))
                return std::nullopt;

            const auto next_stream = file_.tellg();
            const std::uint64_t pos = static_cast<std::uint64_t>(static_cast<std::streamoff>(pos_stream));
            const std::uint64_t next_pos = next_stream == std::streampos(-1)
                ? size_
                : static_cast<std::uint64_t>(static_cast<std::streamoff>(next_stream));

            strip_line_suffix(line);
            if (!starts_with(line, "sfen "))
                continue;

            auto [key, ply] = trim_sfen_ply(line);
            return SfenLine{pos, next_pos, std::move(key), ply};
        }
    }

    void read_moves_after(std::uint64_t offset, const std::string& target, PositionInfo& position)
    {
        file_.clear();
        file_.seekg(static_cast<std::streamoff>(std::min(offset, size_)));
        std::uint16_t section_ply = position.ply;
        bool section_has_moves = false;
        bool has_position = false;
        auto finish_section = [&] {
            if (section_has_moves)
            {
                position.ply = has_position ? std::min(position.ply, section_ply) : section_ply;
                has_position = true;
            }
            section_has_moves = false;
        };
        std::string line;
        while (std::getline(file_, line))
        {
            strip_line_suffix(line);
            if (line.empty())
                continue;
            if (starts_with(line, "sfen "))
            {
                finish_section();
                const auto [key, ply] = trim_sfen_ply(line);
                if (key != target)
                    break;
                section_ply = static_cast<std::uint16_t>(std::clamp(ply, 0, 65535));
                continue;
            }
            if (starts_with(line, "#") || starts_with(line, "//"))
                continue;

            const auto parsed = parse_book_move_line(line, normalize_eval_);
            if (parsed.eval.has_value())
            {
                const MoveInfo move{parsed.move16, *parsed.eval, parsed.depth};
                merge_book_move(position.moves, move);
                section_has_moves = true;
            }
        }
        if (file_.bad())
            throw std::runtime_error("failed to read book: " + path_.string());
        finish_section();
    }

    std::filesystem::path path_;
    bool normalize_eval_ = false;
    std::ifstream file_;
    std::uint64_t size_ = 0;
};

std::unique_ptr<BookProbe> open_book_probe(const std::filesystem::path& path, bool normalize_eval)
{
    if (is_yane_bin_book_path(path))
        return std::make_unique<YbbBookProbe>(path, normalize_eval);
    if (is_split_bin_book_path(path))
        throw std::runtime_error("split ybb is not supported: " + path.string());
    return std::make_unique<DbBookProbe>(path, normalize_eval);
}

const PositionInfo* BookStore::find_position(const std::string& sfen)
{
    const PackedSfen key = PackedSfen::from_sfen(sfen);
    std::scoped_lock lock(mutex_);
    return find_position_locked(key);
}

const PositionInfo* BookStore::find_position(const std::string& sfen) const
{
    const PackedSfen key = PackedSfen::from_sfen(sfen);
    std::scoped_lock lock(mutex_);
    return find_position_locked(key);
}

const PositionInfo* BookStore::find_position(const PackedSfen& key) const
{
    std::scoped_lock lock(mutex_);
    return find_position_locked(key);
}

std::optional<PositionInfo> BookStore::find_position_copy(const std::string& sfen) const
{
    const PackedSfen key = PackedSfen::from_sfen(sfen);
    std::scoped_lock lock(mutex_);
    const auto* position = find_position_locked(key);
    if (position == nullptr)
        return std::nullopt;
    return *position;
}

std::optional<PositionInfo> BookStore::find_position_copy(const PackedSfen& key) const
{
    std::scoped_lock lock(mutex_);
    const auto* position = find_position_locked(key);
    if (position == nullptr)
        return std::nullopt;
    return *position;
}

bool BookStore::try_find_considered_position(const PackedSfen& key, std::optional<PositionInfo>& result, bool* flipped_result) const
{
    std::unique_lock lock(mutex_, std::try_to_lock);
    if (!lock.owns_lock()) return false;
    const auto* direct = find_position_locked(key);
    if (direct && !direct->moves.empty())
    {
        result = *direct;
        if (flipped_result) *flipped_result = false;
    }
    else
    {
        const auto* flipped = find_position_locked(key.flipped());
        if (flipped && !flipped->moves.empty())
        {
            result = *flipped;
            if (flipped_result) *flipped_result = true;
        }
        else
        {
            result.reset();
            if (flipped_result) *flipped_result = false;
        }
    }
    return true;
}

bool BookStore::try_find_playable_position(const PackedSfen& key, std::optional<PositionInfo>& result, bool* flipped_result) const
{
    std::unique_lock lock(mutex_, std::try_to_lock);
    if (!lock.owns_lock()) return false;
    const auto playable = [](const PositionInfo* position) {
        return position && std::any_of(position->moves.begin(), position->moves.end(),
            [](const auto& move) { return is_board_move(move.move16); });
    };
    const auto* position = find_position_locked(key);
    bool flipped = false;
    if (!playable(position))
    {
        position = find_position_locked(key.flipped());
        flipped = true;
    }
    if (playable(position))
        result = *position;
    else
        result.reset();
    if (flipped_result) *flipped_result = result.has_value() && flipped;
    return true;
}

bool BookStore::is_searching(const std::string& sfen, const std::string& flipped_sfen) const
{
    const PackedSfen key = PackedSfen::from_sfen(sfen);
    const PackedSfen flipped_key = PackedSfen::from_sfen(flipped_sfen);

    std::scoped_lock lock(mutex_);
    return searching_.find(key) != searching_.end() || searching_.find(flipped_key) != searching_.end();
}

SearchLease BookStore::try_begin_search(const std::string& sfen, const std::string& flipped_sfen)
{
    const PackedSfen key = PackedSfen::from_sfen(sfen);
    const PackedSfen flipped_key = PackedSfen::from_sfen(flipped_sfen);

    std::scoped_lock lock(mutex_);
    if (searching_.find(key) != searching_.end() || searching_.find(flipped_key) != searching_.end())
        return {};

    SearchLease lease;
    lease.acquired = true;
    lease.sfen = sfen;
    lease.flipped_sfen = flipped_sfen;

    const auto has_board_move = [](const PositionInfo* position) {
        return position && std::any_of(position->moves.begin(), position->moves.end(),
            [](const auto& move) { return is_board_move(move.move16); });
    };
    const auto* position = find_position_locked(key);
    const auto* flipped_position = has_board_move(position) ? nullptr : find_position_locked(flipped_key);
    if (has_board_move(flipped_position)
        || (!position && flipped_position)
        || (position && position->moves.empty() && flipped_position && !flipped_position->moves.empty()))
    {
        lease.sfen = flipped_sfen;
        lease.flipped_sfen = sfen;
        lease.position = *flipped_position;
    }
    else if (position)
        lease.position = *position;

    searching_.insert(key);
    searching_.insert(flipped_key);
    return lease;
}

void BookStore::end_search(const SearchLease& lease)
{
    if (!lease.acquired)
        return;

    std::scoped_lock lock(mutex_);
    searching_.erase(PackedSfen::from_sfen(lease.sfen));
    searching_.erase(PackedSfen::from_sfen(lease.flipped_sfen));
}

void BookStore::update_position_ply(const std::string& sfen, std::uint16_t ply)
{
    (void)update_position_ply(PackedSfen::from_sfen(sfen), ply);
}

bool BookStore::update_position_ply(const PackedSfen& key, std::uint16_t ply)
{
    std::scoped_lock lock(mutex_);
    const auto* existing = find_position_locked(key);
    if (existing == nullptr)
        return false;
    if (existing->ply <= ply)
        return true;
    auto [it, inserted] = memtable_.try_emplace(key, *existing);
    (void)inserted;
    it->second.ply = ply;
    ++revision_;
    if (memtable_.size() >= LsmMemtableFlushThreshold)
        flush_memtable_locked();
    return true;
}

void BookStore::merge_position(const std::string& sfen, std::uint16_t ply, const std::vector<MoveInfo>& moves)
{
    if (moves.empty())
        return;

    const PackedSfen key = PackedSfen::from_sfen(sfen);
    std::scoped_lock lock(mutex_);
    PositionInfo* position = nullptr;
    bool inserted_overlay = false;
    if (auto it = memtable_.find(key); it != memtable_.end())
    {
        position = &it->second;
    }
    else if (const auto* existing = find_position_locked(key))
    {
        auto [it, _] = memtable_.emplace(key, *existing);
        position = &it->second;
        inserted_overlay = true;
    }

    bool changed = false;
    if (position == nullptr)
    {
        position = &memtable_[key];
        ++size_;
        changed = true;
    }
    if (position->moves.empty())
    {
        position->ply = ply;
        changed = true;
    }
    else if (ply < position->ply)
    {
        position->ply = ply;
        changed = true;
    }

    for (const auto& move : moves)
    {
        auto it = std::find_if(position->moves.begin(), position->moves.end(), [&](const MoveInfo& existing) {
            return existing.move16 == move.move16;
        });
        if (it == position->moves.end())
        {
            position->moves.push_back(move);
            changed = true;
        }
        else
        {
            if (it->eval != move.eval || it->depth != move.depth)
            {
                it->eval = move.eval;
                it->depth = move.depth;
                changed = true;
            }
        }
    }

    // Keep the existing order of equal evaluations, including on no-op merges.
    std::stable_sort(position->moves.begin(), position->moves.end(), [](const MoveInfo& lhs, const MoveInfo& rhs) {
        return lhs.eval > rhs.eval;
    });

    if (changed)
    {
        ++revision_;
        if (memtable_.size() >= LsmMemtableFlushThreshold)
            flush_memtable_locked();
    }
    else if (inserted_overlay)
    {
        memtable_.erase(key);
    }
}

std::size_t BookStore::count_save_positions(std::optional<int> ply_limit) const
{
    std::scoped_lock lock(mutex_);
    return count_save_positions_locked(ply_limit);
}

std::vector<BookEntry> BookStore::snapshot_entries() const
{
    std::scoped_lock lock(mutex_);

    Map latest;
    latest.reserve(size_);
    for (const auto& run : runs_)
        for (const auto& entry : *run)
            latest[entry.key] = entry.position;
    for (const auto& [key, position] : memtable_)
        latest[key] = position;

    std::vector<BookEntry> entries;
    entries.reserve(latest.size());
    for (const auto& [key, position] : latest)
        entries.push_back(BookEntry{key, position});
    return entries;
}

std::size_t BookStore::save_yaneuraou_book(
    const std::filesystem::path& path,
    std::optional<int> ply_limit,
    BookProgressCallback progress,
    void* user) const
{
    if (is_yane_bin_book_path(path))
    {
        if (path.has_parent_path())
            std::filesystem::create_directories(path.parent_path());
        const auto tmp_path = temp_book_path(path);
        std::size_t position_count = 0;
        std::vector<RunPtr> runs;

        try
        {
            {
                std::scoped_lock lock(mutex_);
                runs = runs_;
                if (!memtable_.empty())
                    runs.push_back(std::make_shared<Run>(make_sorted_run_from_map(memtable_)));
            }

            struct Cursor {
                const Run* run = nullptr;
                std::size_t index = 0;
            };

            auto make_cursors = [&]() {
                std::vector<Cursor> cursors;
                cursors.reserve(runs.size());
                for (const auto& run : runs)
                    if (run != nullptr && !run->empty())
                        cursors.push_back(Cursor{run.get(), 0});
                return cursors;
            };

            auto current_entry = [](const Cursor& cursor) -> const Entry& {
                return (*cursor.run)[cursor.index];
            };

            auto advance_filtered = [&](Cursor& cursor) {
                while (cursor.index < cursor.run->size())
                {
                    const auto& position = current_entry(cursor).position;
                    if (!position.moves.empty() && (!ply_limit.has_value() || position.ply <= *ply_limit))
                        break;
                    ++cursor.index;
                }
            };

            auto next_entry = [&](std::vector<Cursor>& cursors) -> const Entry* {
                for (auto& cursor : cursors)
                    advance_filtered(cursor);

                std::optional<std::size_t> selected;
                for (std::size_t i = 0; i < cursors.size(); ++i)
                {
                    if (cursors[i].index >= cursors[i].run->size())
                        continue;
                    if (!selected.has_value() || packed_sfen_less(current_entry(cursors[i]).key, current_entry(cursors[*selected]).key))
                        selected = i;
                }
                if (!selected.has_value())
                    return nullptr;

                const PackedSfen selected_key = current_entry(cursors[*selected]).key;
                std::size_t newest_same_key = *selected;
                for (std::size_t i = 0; i < cursors.size(); ++i)
                {
                    if (cursors[i].index >= cursors[i].run->size())
                        continue;
                    if (packed_sfen_equal(current_entry(cursors[i]).key, selected_key))
                        newest_same_key = i;
                }

                const Entry* result = &current_entry(cursors[newest_same_key]);
                for (auto& cursor : cursors)
                {
                    if (cursor.index < cursor.run->size() && packed_sfen_equal(current_entry(cursor).key, selected_key))
                        ++cursor.index;
                }
                return result;
            };

            {
                auto count_cursors = make_cursors();
                while (next_entry(count_cursors) != nullptr)
                {
                    ++position_count;
                    if (user != nullptr && position_count % BookWriteProgressInterval == 0)
                        report_progress(progress, user, BookProgressKind::Progress, position_count, std::nullopt, path);
                }
            }
            report_progress(progress, user, BookProgressKind::Start, 0, position_count, path);

            std::fstream out(tmp_path, std::ios::in | std::ios::out | std::ios::binary | std::ios::trunc);
            if (!out)
                throw std::runtime_error("failed to open temp ybb book: " + tmp_path.string());

            write_ybb_header(out, static_cast<std::uint64_t>(position_count), YaneBinBookFlagMoveDepth, tmp_path);
            const std::uint64_t index_size = YaneBinBookHeaderSize
                + static_cast<std::uint64_t>(position_count) * YaneBinBookIndexRecordSize;
            std::uint64_t index_offset = YaneBinBookHeaderSize;

            auto cursors = make_cursors();
            std::uint64_t moves_offset = 0;
            std::size_t count = 0;
            while (const Entry* entry_source = next_entry(cursors))
            {
                auto moves = entry_source->position.moves;
                if (moves.size() > std::numeric_limits<std::uint16_t>::max())
                    throw std::runtime_error("too many moves in a ybb position");

                sort_and_adjust_moves(moves);

                YaneBinBookIndexEntry entry;
                entry.key = entry_source->key;
                entry.moves_offset = moves_offset;
                entry.ply = entry_source->position.ply;
                entry.move_count = static_cast<std::uint16_t>(moves.size());

                out.seekp(static_cast<std::streamoff>(index_size + moves_offset));
                if (!out)
                    throw std::runtime_error("failed to seek temp ybb moves area: " + tmp_path.string());
                for (const auto& move : moves)
                {
                    write_u16_le(out, move.move16, tmp_path);
                    write_i16_le(out, move.eval, tmp_path);
                    write_u16_le(out, move.depth, tmp_path);
                    moves_offset += YaneBinBookMoveDepthRecordSize;
                }

                out.seekp(static_cast<std::streamoff>(index_offset));
                if (!out)
                    throw std::runtime_error("failed to seek temp ybb index area: " + tmp_path.string());
                write_ybb_index_entry(out, entry, tmp_path);
                index_offset += YaneBinBookIndexRecordSize;

                ++count;
                if (count % BookWriteProgressInterval == 0)
                    report_progress(progress, user, BookProgressKind::Progress, count, position_count, path);
            }
            if (count != position_count)
                throw std::runtime_error("ybb save count mismatch: " + tmp_path.string());

            out.close();
            if (!out)
                throw std::runtime_error("failed to write temp ybb book: " + tmp_path.string());

            replace_book_file(tmp_path, path);
            report_progress(progress, user, BookProgressKind::Done, position_count, position_count, path);
        }
        catch (...)
        {
            std::error_code ec;
            std::filesystem::remove(tmp_path, ec);
            throw;
        }

        return position_count;
    }

    if (is_split_bin_book_path(path))
        throw std::runtime_error("saving split ybb is no longer supported. specify a single .ybb path: " + path.string());

    struct SaveEntry {
        PackedSfen key;
        std::uint16_t ply = 0;
        std::string sfen;
        std::vector<MoveInfo> moves;
    };

    std::vector<SaveEntry> positions;
    {
        std::scoped_lock lock(mutex_);
        const auto entries = snapshot_save_entries_locked(ply_limit, progress, user, path);
        positions.reserve(entries.size());
        std::size_t copied = 0;
        for (const auto& entry : entries)
        {
            positions.push_back(SaveEntry{entry.key, entry.position.ply, {}, entry.position.moves});
            if (user != nullptr && ++copied % BookWriteProgressInterval == 0)
                report_progress(progress, user, BookProgressKind::Progress, copied, std::nullopt, path);
        }
    }

    std::size_t prepared_count = 0;
    for (auto& position : positions)
    {
        position.sfen = trim_sfen(unpack_sfen_bytes(position.key.bytes));
        if (user != nullptr && ++prepared_count % BookWriteProgressInterval == 0)
            report_progress(progress, user, BookProgressKind::Progress, prepared_count, std::nullopt, path);
    }

    std::size_t comparisons = 0;
    std::sort(positions.begin(), positions.end(), [&](const SaveEntry& lhs, const SaveEntry& rhs) {
        if (user != nullptr && ++comparisons % 65536 == 0)
            report_progress(progress, user, BookProgressKind::Progress, comparisons, std::nullopt, path);
        return lhs.sfen < rhs.sfen;
    });

    if (path.has_parent_path())
        std::filesystem::create_directories(path.parent_path());
    report_progress(progress, user, BookProgressKind::Start, 0, positions.size(), path);
    const auto tmp_path = temp_book_path(path);

    try
    {
        std::ofstream out(tmp_path);
        if (!out)
            throw std::runtime_error("failed to open temp book: " + tmp_path.string());

        out << YaneuraOuBookHeaderV1 << '\n';
        out << "# NOE:" << positions.size() << '\n';

        std::size_t count = 0;
        for (const auto& position : positions)
        {
            ++count;
            out << "sfen " << position.sfen << ' ' << position.ply << '\n';

            auto moves = position.moves;
            sort_and_adjust_moves(moves);

            for (const auto& move : moves)
                out << move16_to_usi(move.move16) << " none " << move.eval << ' ' << move.depth << '\n';

            if (count % BookWriteProgressInterval == 0)
                report_progress(progress, user, BookProgressKind::Progress, count, positions.size(), path);
        }

        out.close();
        if (!out)
            throw std::runtime_error("failed to write temp book: " + tmp_path.string());

        replace_book_file(tmp_path, path);
        report_progress(progress, user, BookProgressKind::Done, positions.size(), positions.size(), path);
    }
    catch (...)
    {
        std::error_code ec;
        std::filesystem::remove(tmp_path, ec);
        throw;
    }

    return positions.size();
}

} // namespace bookminer
