#include "config.h"

#include <algorithm>
#include <cctype>
#include <cmath>
#include <fstream>
#include <limits>
#include <optional>
#include <sstream>
#include <stdexcept>

namespace bookminer {

namespace {

std::string read_text_file(const std::filesystem::path& path)
{
    std::ifstream in(path);
    if (!in)
        throw std::runtime_error("failed to open settings file: " + path.string());
    std::ostringstream oss;
    oss << in.rdbuf();
    return oss.str();
}

std::string strip_json5_comments(const std::string& text)
{
    std::string out;
    out.reserve(text.size());

    char string_delimiter = '\0';
    bool escaped = false;
    bool line_comment = false;
    bool block_comment = false;

    for (std::size_t i = 0; i < text.size(); ++i)
    {
        const char ch = text[i];
        const char next = i + 1 < text.size() ? text[i + 1] : '\0';

        if (line_comment)
        {
            if (ch == '\n' || ch == '\r')
            {
                line_comment = false;
                out += ch;
            }
            continue;
        }

        if (block_comment)
        {
            if (ch == '*' && next == '/')
            {
                block_comment = false;
                ++i;
            }
            continue;
        }

        if (string_delimiter)
        {
            out += ch;
            if (escaped)
            {
                escaped = false;
                continue;
            }
            if (ch == '\\')
            {
                escaped = true;
                continue;
            }
            if (ch == string_delimiter)
                string_delimiter = '\0';
            continue;
        }

        if (ch == '"' || ch == '\'')
        {
            string_delimiter = ch;
            out += ch;
            continue;
        }

        if (ch == '/' && next == '/')
        {
            line_comment = true;
            ++i;
            continue;
        }

        if (ch == '/' && next == '*')
        {
            block_comment = true;
            ++i;
            continue;
        }

        out += ch;
    }

    if (block_comment)
        throw std::runtime_error("unterminated JSON5 block comment");
    if (string_delimiter)
        throw std::runtime_error("unterminated JSON5 string");
    return out;
}

void validate_document_shape(const std::string& text, char root)
{
    std::size_t pos = 0;
    if (text.size() >= 3 && static_cast<unsigned char>(text[0]) == 0xef
        && static_cast<unsigned char>(text[1]) == 0xbb && static_cast<unsigned char>(text[2]) == 0xbf)
        pos = 3;
    while (pos < text.size() && std::isspace(static_cast<unsigned char>(text[pos]))) ++pos;
    if (pos == text.size() || text[pos] != root)
        throw std::runtime_error("invalid JSON5 root type");
    std::vector<char> stack{root};
    ++pos;
    char quote = '\0';
    bool escaped = false;
    for (; pos < text.size(); ++pos)
    {
        const char ch = text[pos];
        if (quote)
        {
            if (escaped) { escaped = false; continue; }
            if (ch == '\\') { escaped = true; continue; }
            if (ch == quote) quote = '\0';
            continue;
        }
        if (stack.empty())
        {
            if (!std::isspace(static_cast<unsigned char>(ch)))
                throw std::runtime_error("unexpected text after JSON5 root");
            continue;
        }
        if (ch == '"' || ch == '\'') { quote = ch; continue; }
        if (ch == '{' || ch == '[') { stack.push_back(ch); continue; }
        if (ch == '}' || ch == ']')
        {
            if ((ch == '}' && stack.back() != '{') || (ch == ']' && stack.back() != '['))
                throw std::runtime_error("mismatched JSON5 brackets");
            stack.pop_back();
        }
    }
    if (quote || !stack.empty())
        throw std::runtime_error("unterminated JSON5 document");
}

std::vector<std::string> leaf_object_blocks(const std::string& text)
{
    struct Frame {
        std::size_t start = 0;
        int children = 0;
    };

    std::vector<Frame> stack;
    std::vector<std::string> blocks;
    char string_delimiter = '\0';
    bool escaped = false;

    for (std::size_t i = 0; i < text.size(); ++i)
    {
        const char ch = text[i];

        if (string_delimiter)
        {
            if (escaped)
            {
                escaped = false;
                continue;
            }
            if (ch == '\\')
            {
                escaped = true;
                continue;
            }
            if (ch == string_delimiter)
                string_delimiter = '\0';
            continue;
        }

        if (ch == '"' || ch == '\'')
        {
            string_delimiter = ch;
            continue;
        }

        if (ch == '{')
        {
            if (!stack.empty())
                ++stack.back().children;
            stack.push_back(Frame{i, 0});
            continue;
        }

        if (ch == '}' && !stack.empty())
        {
            const Frame frame = stack.back();
            stack.pop_back();
            if (frame.children == 0 && i >= frame.start)
                blocks.push_back(text.substr(frame.start, i - frame.start + 1));
        }
    }

    return blocks;
}

unsigned parse_hex_escape(const std::string& text, std::size_t& pos, int digits, const std::string& name);
void append_utf8(std::string& out, unsigned codepoint);

std::string decode_field_name(const std::string& raw)
{
    std::string result;
    for (std::size_t pos = 0; pos < raw.size();)
    {
        const char ch = raw[pos++];
        if (ch != '\\') { result += ch; continue; }
        if (pos >= raw.size()) throw std::runtime_error("invalid JSON5 field name escape");
        const char escape = raw[pos++];
        if (escape == 'u' || escape == 'x')
            append_utf8(result, parse_hex_escape(raw, pos, escape == 'u' ? 4 : 2, "field name"));
        else if (escape == '\n') continue;
        else if (escape == '\r') { if (pos < raw.size() && raw[pos] == '\n') ++pos; }
        else if (escape == 'n') result += '\n';
        else if (escape == 'r') result += '\r';
        else if (escape == 't') result += '\t';
        else if (escape == 'b') result += '\b';
        else if (escape == 'f') result += '\f';
        else if (escape == 'v') result += '\v';
        else if (escape == '0') result += '\0';
        else result += escape;
    }
    return result;
}

std::optional<std::size_t> field_value_position(const std::string& object, const std::string& name)
{
    int depth = 0;
    std::optional<std::size_t> found;
    for (std::size_t pos = 0; pos < object.size();)
    {
        const char ch = object[pos];
        if (ch == '{' || ch == '[') { ++depth; ++pos; continue; }
        if (ch == '}' || ch == ']') { --depth; ++pos; continue; }
        std::string key;
        if (ch == '"' || ch == '\'')
        {
            const char quote = ch;
            const auto begin = ++pos;
            bool escaped = false;
            while (pos < object.size())
            {
                const char current = object[pos++];
                if (escaped) { escaped = false; continue; }
                if (current == '\\') { escaped = true; continue; }
                if (current == quote) break;
            }
            if (pos > begin && object[pos - 1] == quote)
                key = object.substr(begin, pos - begin - 1);
        }
        else if (std::isalpha(static_cast<unsigned char>(ch)) || ch == '_' || ch == '$' || ch == '\\')
        {
            const auto begin = pos++;
            while (pos < object.size())
            {
                const unsigned char current = static_cast<unsigned char>(object[pos]);
                if (current == '\\' && pos + 1 < object.size() && object[pos + 1] == 'u')
                {
                    pos += std::min<std::size_t>(6, object.size() - pos);
                    continue;
                }
                if (!std::isalnum(current) && current != '_' && current != '$') break;
                ++pos;
            }
            key = object.substr(begin, pos - begin);
        }
        else { ++pos; continue; }

        if (depth != 1) continue;
        auto value = pos;
        while (value < object.size() && std::isspace(static_cast<unsigned char>(object[value]))) ++value;
        if (value >= object.size() || object[value] != ':') continue;
        if (decode_field_name(key) != name) continue;
        ++value;
        while (value < object.size() && std::isspace(static_cast<unsigned char>(object[value]))) ++value;
        if (found)
            throw std::runtime_error("duplicate setting: " + name);
        found = value;
    }
    return found;
}

unsigned parse_hex_escape(const std::string& text, std::size_t& pos, int digits, const std::string& name)
{
    unsigned value = 0;
    for (int i = 0; i < digits; ++i)
    {
        if (pos >= text.size() || !std::isxdigit(static_cast<unsigned char>(text[pos])))
            throw std::runtime_error("invalid character escape in " + name);
        const unsigned char ch = static_cast<unsigned char>(text[pos++]);
        value = value * 16 + (std::isdigit(ch) ? ch - '0' : std::tolower(ch) - 'a' + 10);
    }
    return value;
}

void append_utf8(std::string& out, unsigned codepoint)
{
    if (codepoint <= 0x7f)
        out += static_cast<char>(codepoint);
    else if (codepoint <= 0x7ff)
    {
        out += static_cast<char>(0xc0 | (codepoint >> 6));
        out += static_cast<char>(0x80 | (codepoint & 0x3f));
    }
    else if (codepoint <= 0xffff)
    {
        out += static_cast<char>(0xe0 | (codepoint >> 12));
        out += static_cast<char>(0x80 | ((codepoint >> 6) & 0x3f));
        out += static_cast<char>(0x80 | (codepoint & 0x3f));
    }
    else
    {
        out += static_cast<char>(0xf0 | (codepoint >> 18));
        out += static_cast<char>(0x80 | ((codepoint >> 12) & 0x3f));
        out += static_cast<char>(0x80 | ((codepoint >> 6) & 0x3f));
        out += static_cast<char>(0x80 | (codepoint & 0x3f));
    }
}

std::optional<std::string> string_field(const std::string& object, const std::string& name)
{
    const auto found = field_value_position(object, name);
    if (!found)
        return std::nullopt;
    std::size_t pos = *found;
    if (pos >= object.size() || (object[pos] != '"' && object[pos] != '\''))
        throw std::runtime_error("expected string for " + name);
    const char quote = object[pos++];
    std::string value;
    while (pos < object.size())
    {
        char ch = object[pos++];
        if (ch == quote)
            return value;
        if (ch != '\\')
        {
            value += ch;
            continue;
        }
        if (pos >= object.size())
            break;
        ch = object[pos++];
        switch (ch)
        {
        case 'n': value += '\n'; break;
        case 'r': value += '\r'; break;
        case 't': value += '\t'; break;
        case 'b': value += '\b'; break;
        case 'f': value += '\f'; break;
        case '\n': break;
        case '\r': if (pos < object.size() && object[pos] == '\n') ++pos; break;
        case 'x': append_utf8(value, parse_hex_escape(object, pos, 2, name)); break;
        case 'u': {
            unsigned codepoint = parse_hex_escape(object, pos, 4, name);
            if (codepoint >= 0xd800 && codepoint <= 0xdbff)
            {
                if (pos + 2 > object.size() || object[pos] != '\\' || object[pos + 1] != 'u')
                    throw std::runtime_error("invalid unicode surrogate in " + name);
                pos += 2;
                const unsigned low = parse_hex_escape(object, pos, 4, name);
                if (low < 0xdc00 || low > 0xdfff)
                    throw std::runtime_error("invalid unicode surrogate in " + name);
                codepoint = 0x10000 + ((codepoint - 0xd800) << 10) + (low - 0xdc00);
            }
            else if (codepoint >= 0xdc00 && codepoint <= 0xdfff)
                throw std::runtime_error("invalid unicode surrogate in " + name);
            append_utf8(value, codepoint);
            break;
        }
        default: value += ch; break;
        }
    }
    throw std::runtime_error("unterminated string for " + name);
}

std::optional<std::uint64_t> unsigned_integer_field(const std::string& object, const std::string& name,
                                                     std::uint64_t minimum, std::uint64_t maximum)
{
    const auto found = field_value_position(object, name);
    if (!found)
        return std::nullopt;
    auto end = *found;
    while (end < object.size() && !std::isspace(static_cast<unsigned char>(object[end]))
           && object[end] != ',' && object[end] != '}' && object[end] != ']')
        ++end;
    const auto text = object.substr(*found, end - *found);
    try
    {
        if (!text.empty() && text[0] != '-')
        {
            const auto prefix = text[0] == '+' ? 1u : 0u;
            const bool hex = text.compare(prefix, 2, "0x") == 0 || text.compare(prefix, 2, "0X") == 0;
            std::size_t parsed = 0;
            const auto value = std::stoull(text, &parsed, hex ? 16 : 10);
            if (parsed == text.size() && value >= minimum && value <= maximum)
                return static_cast<std::uint64_t>(value);
        }
    }
    catch (const std::exception&) {}
    throw std::runtime_error("invalid integer for " + name + ": " + text);
}

std::optional<std::uint32_t> positive_u32_field(const std::string& object, const std::string& name)
{
    const auto found = field_value_position(object, name);
    if (!found)
        return std::nullopt;
    const auto pos = *found;
    auto end = pos;
    while (end < object.size() && !std::isspace(static_cast<unsigned char>(object[end]))
           && object[end] != ',' && object[end] != '}' && object[end] != ']')
        ++end;
    const auto text = object.substr(pos, end - pos);
    try
    {
        std::size_t parsed = 0;
        const auto prefix = text.find_first_not_of("+-");
        const int base = prefix != std::string::npos && text.compare(prefix, 2, "0x") == 0 ? 16 :
                         prefix != std::string::npos && text.compare(prefix, 2, "0X") == 0 ? 16 : 10;
        const auto value = std::stoll(text, &parsed, base);
        if (parsed == text.size() && value > 0
            && static_cast<unsigned long long>(value) <= std::numeric_limits<std::uint32_t>::max())
            return static_cast<std::uint32_t>(value);
    }
    catch (const std::exception&) {}
    throw std::runtime_error("invalid positive integer for " + name + ": " + text);
}

std::optional<double> node_ratio_field(const std::string& object, const std::string& name)
{
    const auto found = field_value_position(object, name);
    if (!found) return std::nullopt;
    const auto pos = *found;
    auto end = pos;
    while (end < object.size() && !std::isspace(static_cast<unsigned char>(object[end]))
           && object[end] != ',' && object[end] != '}' && object[end] != ']') ++end;
    const auto text = object.substr(pos, end - pos);
    try {
        std::size_t parsed = 0;
        const double value = std::stod(text, &parsed);
        if (parsed == text.size() && std::isfinite(value) && value > 0 && value <= 100)
            return value;
    } catch (const std::exception&) {}
    throw std::runtime_error("invalid consecutive_node_ratio (must be > 0 and <= 100): " + text);
}

std::string filename_stem_or_default(const std::string& path, const std::string& fallback)
{
    if (path.empty())
        return fallback;
    const auto stem = std::filesystem::path(path).stem().string();
    return stem.empty() ? fallback : stem;
}

} // namespace

std::vector<EngineConfig> load_engine_settings(const std::filesystem::path& path)
{
    if (!std::filesystem::is_regular_file(path))
        return {};

    const std::string text = strip_json5_comments(read_text_file(path));
    validate_document_shape(text, '[');
    std::vector<EngineConfig> engines;

    for (const auto& object : leaf_object_blocks(text))
    {
        auto path_value = string_field(object, "path");
        if (!path_value.has_value())
            continue;

        EngineConfig config;
        config.path = *path_value;
        config.name = string_field(object, "name").value_or(filename_stem_or_default(config.path, "engine"));

        if (auto value = unsigned_integer_field(object, "nodes", 1, std::numeric_limits<std::uint64_t>::max()))
            config.nodes = *value;
        if (auto value = unsigned_integer_field(object, "multi", 1, std::numeric_limits<int>::max()))
            config.multi = static_cast<int>(*value);
        if (auto value = unsigned_integer_field(object, "multipv", 1, std::numeric_limits<int>::max()))
            config.multipv = static_cast<int>(*value);
        if (auto value = unsigned_integer_field(object, "multipv_delta", 0, std::numeric_limits<int>::max()))
            config.multipv_delta = static_cast<int>(*value);

        engines.push_back(std::move(config));
    }

    return engines;
}

BookMinerSettings load_book_miner_settings(const std::vector<std::filesystem::path>& candidate_paths)
{
    BookMinerSettings settings;

    std::filesystem::path selected;
    for (const auto& path : candidate_paths)
    {
        if (std::filesystem::is_regular_file(path))
        {
            selected = path;
            break;
        }
    }

    if (selected.empty())
        return settings;

    const std::string text = strip_json5_comments(read_text_file(selected));
    validate_document_shape(text, '{');

    const auto apply_positive_int = [&](const std::string& name, int& target) {
        if (auto value = positive_u32_field(text, name))
        {
            if (*value > static_cast<std::uint32_t>(std::numeric_limits<int>::max()))
                throw std::runtime_error("integer out of range for " + name);
            target = static_cast<int>(*value);
        }
    };
    apply_positive_int("auto_save_interval_seconds", settings.auto_save_interval_seconds);
    apply_positive_int("max_book_ply", settings.max_book_ply);
    if (auto value = node_ratio_field(text, "consecutive_node_ratio"))
        settings.consecutive_node_ratio = *value;
    const auto trim_setting = [](const std::string& value, const std::string& name) {
        const auto first = value.find_first_not_of(" \t\r\n");
        if (first == std::string::npos)
            throw std::runtime_error(name + " must not be empty");
        return value.substr(first, value.find_last_not_of(" \t\r\n") - first + 1);
    };
    if (auto value = string_field(text, "peta_next_start_sfens_path"))
        settings.peta_next_start_sfens_path = trim_setting(*value, "peta_next_start_sfens_path");
    if (auto value = string_field(text, "peta_shock_engine_path"))
        settings.peta_shock_engine_path = trim_setting(*value, "peta_shock_engine_path");
    if (auto value = positive_u32_field(text, "peta_shock_threads"))
        settings.peta_shock_threads = *value;

    return settings;
}

} // namespace bookminer
