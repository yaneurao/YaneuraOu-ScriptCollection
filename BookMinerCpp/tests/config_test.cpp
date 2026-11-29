#include "config.h"
#include <filesystem>
#include <fstream>
#include <stdexcept>

int main(int argc, char** argv)
{
    if (argc != 2) return 2;
    const std::filesystem::path path(argv[1]);
    {
        std::ofstream out(path);
        out << "{}";
    }
    const auto defaults = bookminer::load_book_miner_settings({path});
    if (defaults.consecutive_node_ratio != 0.8) throw std::runtime_error("node ratio default changed");
    if (defaults.peta_shock_engine_path != "YO-MATERIAL.exe" || defaults.peta_shock_threads != 4)
        throw std::runtime_error("peta shock defaults changed");
    { std::ofstream out(path, std::ios::binary); out << "{// comment\rmax_book_ply: 123}"; }
    if (bookminer::load_book_miner_settings({path}).max_book_ply != 123)
        throw std::runtime_error("CR-terminated JSON5 comment was not handled");
    for (const char* invalid : {"{max_book_ply: 200", "{max_book_ply: 200]", "[]", "{} trailing",
                                "{note: 'unfinished}", "{max_book_ply: 200 /* unfinished"})
    {
        { std::ofstream out(path); out << invalid; }
        try { (void)bookminer::load_book_miner_settings({path}); }
        catch (const std::exception&) { continue; }
        throw std::runtime_error(std::string("invalid settings document accepted: ") + invalid);
    }
    for (const char* invalid : {"[{path: 'engine'}", "{path: 'engine'}", "[] extra", "[/*unfinished"})
    {
        { std::ofstream out(path); out << invalid; }
        try { (void)bookminer::load_engine_settings(path); }
        catch (const std::exception&) { continue; }
        throw std::runtime_error(std::string("invalid engine settings document accepted: ") + invalid);
    }
    {
        std::ofstream out(path);
        out << R"({memo: ' max_book_ply: 7, peta_shock_threads: 99', nested: {max_book_ply: 3}, max_book_ply: 180, peta_shock_threads: 4})";
    }
    const auto guarded = bookminer::load_book_miner_settings({path});
    if (guarded.max_book_ply != 180 || guarded.peta_shock_threads != 4)
        throw std::runtime_error("nested fields or string contents were mistaken for top-level settings");
    for (const char* text : {R"({"max_book_\u0070ly": 111})", R"({max_book_\u0070ly: 111})",
                             R"({\u006dax_book_ply: 111})"})
    {
        { std::ofstream out(path); out << text; }
        if (bookminer::load_book_miner_settings({path}).max_book_ply != 111)
            throw std::runtime_error("escaped JSON5 field name was not decoded");
    }
    {
        std::ofstream out(path);
        out << R"({max_book_ply: 100, "max_book_\u0070ly": 200})";
    }
    try
    {
        (void)bookminer::load_book_miner_settings({path});
        throw std::runtime_error("escaped duplicate BookMiner setting accepted");
    }
    catch (const std::runtime_error& error)
    {
        if (std::string(error.what()).find("duplicate setting: max_book_ply") == std::string::npos) throw;
    }
    {
        std::ofstream out(path);
        out << "{max_book_ply: 100, 'max_book_ply': 200}";
    }
    try
    {
        (void)bookminer::load_book_miner_settings({path});
        throw std::runtime_error("duplicate BookMiner setting accepted");
    }
    catch (const std::runtime_error& error)
    {
        if (std::string(error.what()).find("duplicate setting: max_book_ply") == std::string::npos) throw;
    }
    {
        std::ofstream out(path);
        out << "{auto_save_interval_seconds: 0x78, max_book_ply: +200}";
    }
    const auto integer_settings = bookminer::load_book_miner_settings({path});
    if (integer_settings.auto_save_interval_seconds != 120 || integer_settings.max_book_ply != 200)
        throw std::runtime_error("valid JSON5 integers were not parsed correctly");
    for (const char* name : {"auto_save_interval_seconds", "max_book_ply"})
    {
        for (const char* value : {"0", "-1", "1.5", "true", "2147483648", "10oops"})
        {
            { std::ofstream out(path); out << "{" << name << ": " << value << "}"; }
            try { (void)bookminer::load_book_miner_settings({path}); }
            catch (const std::exception&) { continue; }
            throw std::runtime_error(std::string("invalid integer accepted for ") + name + ": " + value);
        }
    }
    {
        std::ofstream out(path);
        out << R"({peta_shock_engine_path: '  dir\\engine.exe  ', peta_shock_threads: 4, peta_next_start_sfens_path: 'book/a//b.txt'})";
    }
    auto settings = bookminer::load_book_miner_settings({path});
    if (settings.peta_shock_engine_path != R"(dir\engine.exe)" || settings.peta_shock_threads != 4
        || settings.peta_next_start_sfens_path != "book/a//b.txt")
        throw std::runtime_error("JSON5 path or thread settings were not read correctly");

    { std::ofstream out(path); out << "{consecutive_node_ratio: 0.45}"; }
    if (bookminer::load_book_miner_settings({path}).consecutive_node_ratio != 0.45)
        throw std::runtime_error("node ratio not loaded");
    for (const char* value : {"0", "-1", "101", "NaN", "true", "0.7oops"})
    {
        { std::ofstream out(path); out << "{consecutive_node_ratio: " << value << "}"; }
        try { (void)bookminer::load_book_miner_settings({path}); }
        catch (const std::exception&) { continue; }
        throw std::runtime_error(std::string("invalid node ratio accepted: ") + value);
    }

    for (const char* value : {"0", "-1", "1.5", "true", "4294967296"})
    {
        { std::ofstream out(path); out << "{peta_shock_threads: " << value << "}"; }
        try { (void)bookminer::load_book_miner_settings({path}); }
        catch (const std::exception&) { continue; }
        throw std::runtime_error(std::string("invalid thread count accepted: ") + value);
    }
    {
        std::ofstream out(path);
        out << "{peta_shock_engine_path: '  '}";
    }
    try
    {
        (void)bookminer::load_book_miner_settings({path});
        throw std::runtime_error("empty peta shock path accepted");
    }
    catch (const std::runtime_error& error)
    {
        if (std::string(error.what()).find("must not be empty") == std::string::npos)
            throw;
    }
    {
        std::ofstream out(path);
        out << R"([{path: 'engine\u0020one', name: 'test//name nodes: 2', nodes: 100}])";
    }
    const auto engines = bookminer::load_engine_settings(path);
    if (engines.size() != 1 || engines[0].path != "engine one"
        || engines[0].name != "test//name nodes: 2" || engines[0].nodes != 100)
        throw std::runtime_error("engine JSON5 strings were not decoded correctly");
    {
        std::ofstream out(path);
        out << "[{path: 'engine', nodes: 0x1000, multi: +2, multipv: 4, multipv_delta: 0}]";
    }
    const auto numeric_engines = bookminer::load_engine_settings(path);
    if (numeric_engines.size() != 1 || numeric_engines[0].nodes != 4096
        || numeric_engines[0].multi != 2 || numeric_engines[0].multipv_delta != 0)
        throw std::runtime_error("engine JSON5 integer fields were not parsed correctly");
    { std::ofstream out(path); out << R"([{path: 'engine', "n\x6fdes": 321}])"; }
    const auto escaped_engines = bookminer::load_engine_settings(path);
    if (escaped_engines.size() != 1 || escaped_engines[0].nodes != 321)
        throw std::runtime_error("escaped engine field name was not decoded");
    {
        std::ofstream out(path);
        out << R"([{path: 'real', nodes: 100, extra: {path: 'not-an-engine', nodes: 1}},
                   {path: 'second', nodes: 200, tags: [{path: 'also-not-an-engine'}]}])";
    }
    const auto nested_engines = bookminer::load_engine_settings(path);
    if (nested_engines.size() != 2 || nested_engines[0].path != "real"
        || nested_engines[0].nodes != 100 || nested_engines[1].path != "second"
        || nested_engines[1].nodes != 200)
        throw std::runtime_error("nested objects affected engine selection");
    for (const char* name : {"nodes", "multi", "multipv", "multipv_delta"})
    {
        for (const char* value : {"-1", "1.5", "true", "12oops", "18446744073709551616"})
        {
            { std::ofstream out(path); out << "[{path: 'engine', " << name << ": " << value << "}]"; }
            try { (void)bookminer::load_engine_settings(path); }
            catch (const std::exception&) { continue; }
            throw std::runtime_error(std::string("invalid engine integer accepted for ") + name + ": " + value);
        }
    }
    for (const char* name : {"multi", "multipv", "multipv_delta"})
    {
        { std::ofstream out(path); out << "[{path: 'engine', " << name << ": 2147483648}]"; }
        try { (void)bookminer::load_engine_settings(path); }
        catch (const std::exception&) { continue; }
        throw std::runtime_error(std::string("oversized engine integer accepted for ") + name);
    }
    for (const char* name : {"nodes", "multipv"})
    {
        { std::ofstream out(path); out << "[{path: 'engine', " << name << ": 0}]"; }
        try { (void)bookminer::load_engine_settings(path); }
        catch (const std::exception&) { continue; }
        throw std::runtime_error(std::string("zero engine integer accepted for ") + name);
    }
    { std::ofstream out(path); out << "[{path: 'disabled', multi: 0}]"; }
    const auto disabled = bookminer::load_engine_settings(path);
    if (disabled.size() != 1 || disabled[0].multi != 0)
        throw std::runtime_error("disabled engine setting was not retained");
    { std::ofstream out(path); out << "[{path: 'engine', nodes: 100, nodes: 200}]"; }
    try
    {
        (void)bookminer::load_engine_settings(path);
        throw std::runtime_error("duplicate engine setting accepted");
    }
    catch (const std::runtime_error& error)
    {
        if (std::string(error.what()).find("duplicate setting: nodes") == std::string::npos) throw;
    }
}
