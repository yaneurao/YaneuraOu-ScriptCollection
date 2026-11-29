#include "usi_engine.h"

#include "book_store.h"
#include "sfen_position.h"

#include <algorithm>
#include <atomic>
#include <cerrno>
#include <chrono>
#include <charconv>
#include <cmath>
#include <cstdlib>
#include <exception>
#include <limits>
#include <mutex>
#include <sstream>
#include <stdexcept>
#include <thread>
#include <utility>

#ifdef _WIN32
#include <io.h>
#else
#include <fcntl.h>
#include <pthread.h>
#include <signal.h>
#include <sys/wait.h>
#include <unistd.h>
#endif

namespace bookminer {

namespace {

bool starts_with(const std::string& text, const std::string& prefix)
{
    return text.size() >= prefix.size() && text.compare(0, prefix.size(), prefix) == 0;
}

bool is_engine_error_line(const std::string& line)
{
    // These YaneuraOu messages describe loading and include user paths.
    if (starts_with(line, "info string read engine options, path = ")
        || starts_with(line, "info string loading eval file : ")
        || starts_with(line, "info string loading progress file : ")
        || starts_with(line, "info string read book file : ")
        || starts_with(line, "info string book file fallback : ")
        || starts_with(line, "info string priority book file exists twice. use : ")
        || starts_with(line, "info string serialized filename = ")
        || starts_with(line, "info string Start loading the model file, path = ")
        || starts_with(line, "info string The model file has been loaded, path = "))
        return false;
    return line.find("Error") != std::string::npos || starts_with(line, "info string CRITICAL ERROR:");
}

std::vector<std::string> split_ws(const std::string& line)
{
    std::istringstream iss(line);
    std::vector<std::string> out;
    std::string token;
    while (iss >> token)
        out.push_back(token);
    return out;
}

int index_of(const std::vector<std::string>& tokens, const std::string& needle)
{
    const auto it = std::find(tokens.begin(), tokens.end(), needle);
    if (it == tokens.end())
        return -1;
    return static_cast<int>(std::distance(tokens.begin(), it));
}

int clamp_cp_eval(int value)
{
    return std::min(ValueEvalClamp, std::max(-ValueEvalClamp, value));
}

int parse_mate_eval(const std::string& value)
{
    if (value == "+")
        return ValueMate - 1;
    if (value == "-")
        return -ValueMate + 1;
    // stoi("-0") loses the sign, but USI uses it for an already-mated side.
    if (value == "-0")
        return -ValueMate;

    const int mate_ply = std::stoi(value);
    if (mate_ply > 0)
        return ValueMate - mate_ply;
    if (mate_ply < 0)
        return -ValueMate - mate_ply;
    return ValueMate;
}

int legal_move_count_for_position_command(const std::string& command)
{
    const auto parsed = parse_position_command(command);
    auto position = SfenPosition::from_sfen(parsed.start_sfen_with_ply);
    for (const auto& move : parsed.moves)
        position.push_usi(move);
    return static_cast<int>(position.legal_moves().size());
}

std::filesystem::path resolve_local_engine_path(const std::filesystem::path& app_dir, const std::string& path)
{
    std::filesystem::path engine_path(path);
    if (engine_path.is_relative())
        engine_path = app_dir / engine_path;
    return std::filesystem::absolute(engine_path).lexically_normal();
}

#ifndef _WIN32
// A closed engine pipe must become an EPIPE error, not terminate BookMiner.
ssize_t write_without_sigpipe(int fd, const char* data, std::size_t size)
{
    sigset_t blocked, old_mask, pending;
    sigemptyset(&blocked);
    sigaddset(&blocked, SIGPIPE);
    if (pthread_sigmask(SIG_BLOCK, &blocked, &old_mask) != 0)
        throw std::runtime_error("failed to block SIGPIPE");
    sigpending(&pending);
    const bool already_pending = sigismember(&pending, SIGPIPE) == 1;
    const ssize_t result = write(fd, data, size);
    const int saved_errno = errno;
    if (result < 0 && saved_errno == EPIPE && !already_pending)
    {
        sigpending(&pending);
        if (sigismember(&pending, SIGPIPE) == 1)
        {
            int received = 0;
            sigwait(&blocked, &received);
        }
    }
    pthread_sigmask(SIG_SETMASK, &old_mask, nullptr);
    errno = saved_errno;
    return result;
}
#endif

#ifdef _WIN32
std::string quote_for_windows_command_line(const std::filesystem::path& path)
{
    std::string s = path.string();
    std::string out = "\"";
    for (char ch : s)
    {
        if (ch == '"')
            out += "\\\"";
        else
            out += ch;
    }
    out += "\"";
    return out;
}
#endif

} // namespace

int evalstr_to_int(const std::string& type, const std::string& value)
{
    if (type == "cp")
        return clamp_cp_eval(std::stoi(value));
    if (type == "mate")
        return parse_mate_eval(value);
    throw std::runtime_error("parse eval error: " + type + "," + value);
}

UsiEngine::UsiEngine(int thread_id, EngineConfig config, std::filesystem::path app_dir)
    : thread_id_(thread_id)
    , config_(std::move(config))
    , app_dir_(std::move(app_dir))
{
}

UsiEngine::~UsiEngine()
{
    close_process();
}

void UsiEngine::start(const LogCallback& log)
{
    if (started_)
        return;

    const bool command_mode = starts_with(config_.path, "ssh ");
    const auto engine_path = command_mode ? std::filesystem::path{} : resolve_local_engine_path(app_dir_, config_.path);
    if (!command_mode && !std::filesystem::is_regular_file(engine_path))
        throw std::runtime_error("engine not found: " + engine_path.string());

#ifdef _WIN32
    SECURITY_ATTRIBUTES sa{};
    sa.nLength = sizeof(sa);
    sa.bInheritHandle = TRUE;

    struct HandleGuard {
        HANDLE handle = nullptr;
        ~HandleGuard() { if (handle) CloseHandle(handle); }
    } child_stdin_read, child_stdin_write, child_stdout_read, child_stdout_write;
    if (!CreatePipe(&child_stdin_read.handle, &child_stdin_write.handle, &sa, 0))
        throw std::runtime_error("CreatePipe stdin failed");
    if (!CreatePipe(&child_stdout_read.handle, &child_stdout_write.handle, &sa, 0))
        throw std::runtime_error("CreatePipe stdout failed");

    if (!SetHandleInformation(child_stdin_write.handle, HANDLE_FLAG_INHERIT, 0)
        || !SetHandleInformation(child_stdout_read.handle, HANDLE_FLAG_INHERIT, 0))
        throw std::runtime_error("failed to configure engine pipe inheritance");

    STARTUPINFOA si{};
    si.cb = sizeof(si);
    si.dwFlags = STARTF_USESTDHANDLES;
    si.hStdInput = child_stdin_read.handle;
    si.hStdOutput = child_stdout_write.handle;
    si.hStdError = child_stdout_write.handle;

    PROCESS_INFORMATION pi{};

    std::filesystem::path cwd = app_dir_;
    std::string command_line;
    if (command_mode)
    {
        command_line = config_.path;
    }
    else
    {
        cwd = engine_path.parent_path();
        command_line = quote_for_windows_command_line(engine_path);
    }

    std::string cwd_string = cwd.string();
    if (!CreateProcessA(nullptr, command_line.data(), nullptr, nullptr, TRUE, 0, nullptr, cwd_string.c_str(), &si, &pi))
        throw std::runtime_error("CreateProcess failed: " + command_line);

    child_stdin_write_ = std::exchange(child_stdin_write.handle, nullptr);
    child_stdout_read_ = std::exchange(child_stdout_read.handle, nullptr);
    CloseHandle(std::exchange(child_stdin_read.handle, nullptr));
    CloseHandle(std::exchange(child_stdout_write.handle, nullptr));
    process_ = pi.hProcess;
    thread_ = pi.hThread;
#else
    struct PipeGuard {
        int fds[2] = {-1, -1};
        ~PipeGuard() { for (int fd : fds) if (fd >= 0) close(fd); }
    } stdin_pipe, stdout_pipe;
    if (pipe(stdin_pipe.fds) != 0 || pipe(stdout_pipe.fds) != 0)
        throw std::runtime_error("pipe failed");
    // Only the dup2-created standard streams belong in the child process.
    // In particular, later engines must not retain earlier engines' pipes.
    for (int fd : {stdin_pipe.fds[0], stdin_pipe.fds[1], stdout_pipe.fds[0], stdout_pipe.fds[1]})
    {
        const int flags = fcntl(fd, F_GETFD);
        if (flags < 0 || fcntl(fd, F_SETFD, flags | FD_CLOEXEC) < 0)
            throw std::runtime_error("failed to configure engine pipe inheritance");
    }

    const pid_t pid = fork();
    if (pid < 0)
        throw std::runtime_error("fork failed");

    if (pid == 0)
    {
        if (!command_mode)
            chdir(engine_path.parent_path().c_str());
        else
            chdir(app_dir_.c_str());

        dup2(stdin_pipe.fds[0], STDIN_FILENO);
        dup2(stdout_pipe.fds[1], STDOUT_FILENO);
        dup2(stdout_pipe.fds[1], STDERR_FILENO);

        close(stdin_pipe.fds[0]);
        close(stdin_pipe.fds[1]);
        close(stdout_pipe.fds[0]);
        close(stdout_pipe.fds[1]);

        if (command_mode)
        {
            execl("/bin/sh", "sh", "-lc", config_.path.c_str(), static_cast<char*>(nullptr));
        }
        else
        {
            execl(engine_path.c_str(), engine_path.filename().c_str(), static_cast<char*>(nullptr));
        }
        _exit(127);
    }

    pid_ = pid;
    child_stdin_write_ = std::exchange(stdin_pipe.fds[1], -1);
    child_stdout_read_ = std::exchange(stdout_pipe.fds[0], -1);
    close(std::exchange(stdin_pipe.fds[0], -1));
    close(std::exchange(stdout_pipe.fds[1], -1));
#endif

    started_ = true;
    send_line("usi");
    wait_usi("usiok", log);
}

void UsiEngine::isready(const LogCallback& log)
{
    send_line("isready");
    wait_usi("readyok", log);
}

void UsiEngine::usinewgame(const LogCallback& log)
{
    send_line("usinewgame");
    send_line("isready");
    wait_usi("readyok", log);
}

EngineGoResult UsiEngine::go(const std::string& position_command, double node_ratio, const LogCallback& log)
{
    const int multipv_step = std::max(1, config_.multipv);
    const int multipv_limit = std::max(1, legal_move_count_for_position_command(position_command));
    int multipv = std::min(multipv_step, multipv_limit);
    const int multipv_delta = std::max(0, config_.multipv_delta);

    send_line("setoption name MultiPV value " + std::to_string(multipv));
    auto position_tokens = split_ws(position_command);
    if (!position_tokens.empty() && position_tokens.front() == "position")
        position_tokens.erase(position_tokens.begin());
    std::ostringstream normalized_position;
    for (std::size_t i = 0; i < position_tokens.size(); ++i)
        normalized_position << (i ? " " : "") << position_tokens[i];
    send_line("position " + normalized_position.str());

    const long double scaled_nodes = static_cast<long double>(config_.nodes) * node_ratio;
    const auto base_nodes = scaled_nodes >= static_cast<long double>(std::numeric_limits<std::uint64_t>::max())
        ? std::numeric_limits<std::uint64_t>::max()
        : static_cast<std::uint64_t>(std::round(scaled_nodes));
    std::uint64_t nodes = std::max<std::uint64_t>(1, base_nodes);
    const std::uint64_t half_nodes = std::max<std::uint64_t>(1, nodes / 2);
    std::uint64_t searched_nodes = 0;
    std::uint64_t current_go_requested_nodes = nodes;
    std::optional<std::uint64_t> current_go_reported_nodes;
    auto send_go = [&](std::uint64_t search_nodes) {
        current_go_requested_nodes = std::max<std::uint64_t>(1, search_nodes);
        current_go_reported_nodes.reset();
        send_line("go nodes " + std::to_string(current_go_requested_nodes));
    };
    send_go(nodes);

    std::map<int, EngineMoveInfo> moves;
    std::vector<EngineMoveInfo> previous_node;

    while (true)
    {
        auto line = read_line();
        if (!line.has_value())
            throw std::runtime_error("engine output closed during go, thread_id=" + std::to_string(thread_id_));

        if (is_engine_error_line(*line))
        {
            connection_broken_ = true;
            throw std::runtime_error("Engine Error! : " + *line);
        }

        const auto tokens = split_ws(*line);
        if (tokens.empty())
            continue;

        if (tokens[0] == "bestmove")
        {
            const auto count = current_go_reported_nodes.value_or(current_go_requested_nodes);
            searched_nodes += std::min(count, std::numeric_limits<std::uint64_t>::max() - searched_nodes);

            std::vector<EngineMoveInfo> node;
            for (int i = 1;; ++i)
            {
                auto it = moves.find(i);
                if (it == moves.end())
                    break;
                // An interrupted MultiPV update can leave an older rank with
                // the same move. Keep the higher-ranked entry and its score.
                if (std::none_of(node.begin(), node.end(), [&](const auto& entry) {
                        return entry.move == it->second.move;
                    }))
                    node.push_back(it->second);
            }

            if (tokens.size() < 2)
                throw std::runtime_error("engine returned invalid bestmove: " + *line);
            if (tokens[1] == "win" || tokens[1] == "none" || tokens[1] == "0000")
                return EngineGoResult{{}, searched_nodes};

            if (!previous_node.empty() && node.size() < static_cast<std::size_t>(multipv))
            {
                log("[EngineWarning] Re-search returned incomplete MultiPV; using the previous search result.");
                return EngineGoResult{std::move(previous_node), searched_nodes};
            }
            // A value-based resignation may still have a scored PV for legal moves.
            if (tokens[1] == "resign")
                return EngineGoResult{std::move(node), searched_nodes};
            if (node.empty())
                throw std::runtime_error("engine returned bestmove without a score and PV: " + *line);
            if (!node.empty() && tokens[1] != node.front().move)
                throw std::runtime_error("engine bestmove does not match the last PV: " + *line);

            if (static_cast<int>(node.size()) == multipv && !node.empty()
                && std::abs(node.front().eval - node.back().eval) <= multipv_delta)
            {
                if (multipv >= multipv_limit)
                    return EngineGoResult{std::move(node), searched_nodes};

                previous_node = node;
                moves.clear();
                multipv = std::min(multipv + multipv_step, multipv_limit);
                nodes = half_nodes;
                send_line("setoption name MultiPV value " + std::to_string(multipv));
                send_go(nodes);
                continue;
            }

            return EngineGoResult{std::move(node), searched_nodes};
        }

        if (tokens[0] != "info" || (tokens.size() > 1 && tokens[1] == "string"))
            continue;

        // Each info line reports the cumulative nodes for this go, including
        // MultiPV lines. Do not count the same search once per PV.
        for (std::size_t i = 1; i + 1 < tokens.size(); ++i)
        {
            if (tokens[i] == "pv" || tokens[i] == "string")
                break;
            if (tokens[i] != "nodes")
                continue;
            std::uint64_t count = 0;
            const auto& value = tokens[i + 1];
            const auto parsed = std::from_chars(value.data(), value.data() + value.size(), count);
            if (parsed.ec == std::errc{} && parsed.ptr == value.data() + value.size())
                current_go_reported_nodes = std::max(current_go_reported_nodes.value_or(0), count);
            break;
        }

        const int mpv_index = index_of(tokens, "multipv");
        int mpv = 1;
        if (mpv_index != -1)
        {
            if (static_cast<std::size_t>(mpv_index + 1) >= tokens.size())
                continue;
            try { mpv = std::stoi(tokens[static_cast<std::size_t>(mpv_index + 1)]); }
            catch (const std::exception&) { continue; }
            if (mpv < 1 || mpv > multipv)
                continue;
        }
        const int score_index = index_of(tokens, "score");
        const int pv_index = index_of(tokens, "pv");
        if (score_index == -1 || pv_index == -1 || pv_index < score_index + 3)
            continue;
        if (static_cast<std::size_t>(score_index + 2) >= tokens.size() || static_cast<std::size_t>(pv_index + 1) >= tokens.size())
            continue;

        const std::string move = tokens[static_cast<std::size_t>(pv_index + 1)];
        if (move == "win" || move == "resign")
            continue;

        try {
            moves[mpv] = EngineMoveInfo{move, evalstr_to_int(tokens[static_cast<std::size_t>(score_index + 1)], tokens[static_cast<std::size_t>(score_index + 2)])};
        } catch (const std::exception&) {
            log("[EngineWarning] Invalid score in engine output: " + *line);
        }
    }
}

void UsiEngine::send_line(const std::string& command)
{
    const std::string line = command + "\n";
#ifdef _WIN32
    const char* data = line.data();
    std::size_t remaining = line.size();
    while (remaining > 0)
    {
        const auto chunk = static_cast<DWORD>(std::min<std::size_t>(remaining, std::numeric_limits<DWORD>::max()));
        DWORD written = 0;
        if (!WriteFile(child_stdin_write_, data, chunk, &written, nullptr) || written == 0)
        {
            connection_broken_ = true;
            throw std::runtime_error("failed to write to engine stdin");
        }
        data += written;
        remaining -= written;
    }
#else
    const char* data = line.data();
    std::size_t remaining = line.size();
    while (remaining > 0)
    {
        const ssize_t n = write_without_sigpipe(child_stdin_write_, data, remaining);
        if (n < 0 && errno == EINTR)
            continue;
        if (n <= 0)
        {
            connection_broken_ = true;
            throw std::runtime_error("failed to write to engine stdin");
        }
        data += n;
        remaining -= static_cast<std::size_t>(n);
    }
#endif
}

std::optional<std::string> UsiEngine::read_line()
{
    std::string line;
    char ch = '\0';
    while (true)
    {
#ifdef _WIN32
        DWORD read_size = 0;
        if (!ReadFile(child_stdout_read_, &ch, 1, &read_size, nullptr) || read_size == 0)
        {
            connection_broken_ = true;
            return std::nullopt;
        }
#else
        const ssize_t n = read(child_stdout_read_, &ch, 1);
        if (n == 0)
        {
            connection_broken_ = true;
            return std::nullopt;
        }
        if (n < 0)
        {
            if (errno == EINTR)
                continue;
            connection_broken_ = true;
            return std::nullopt;
        }
#endif
        if (ch == '\n')
            break;
        if (ch != '\r')
            line += ch;
    }
    return line;
}

void UsiEngine::wait_usi(const std::string& wait_text, const LogCallback&)
{
    while (true)
    {
        auto line = read_line();
        if (!line.has_value())
            throw std::runtime_error("engine output closed while waiting " + wait_text + ", thread_id=" + std::to_string(thread_id_));
        if (is_engine_error_line(*line))
        {
            connection_broken_ = true;
            throw std::runtime_error("Engine Error! : " + *line);
        }
        if (*line == wait_text)
            return;
    }
}

bool UsiEngine::process_alive() const noexcept
{
    if (!started_)
        return false;
#ifdef _WIN32
    return process_ && WaitForSingleObject(process_, 0) == WAIT_TIMEOUT;
#else
    if (pid_ <= 0)
        return false;
    siginfo_t info{};
    if (waitid(P_PID, static_cast<id_t>(pid_), &info, WEXITED | WNOHANG | WNOWAIT) == 0)
        return info.si_pid == 0;
    return errno != ECHILD;
#endif
}

void UsiEngine::close_process()
{
    if (!started_)
        return;

    try
    {
        send_line("quit");
    }
    catch (...)
    {
    }

#ifdef _WIN32
    if (child_stdin_write_)
        CloseHandle(child_stdin_write_);
    if (child_stdout_read_)
        CloseHandle(child_stdout_read_);
    if (process_)
    {
        if (WaitForSingleObject(process_, 3000) == WAIT_TIMEOUT)
        {
            TerminateProcess(process_, 1);
            WaitForSingleObject(process_, 1000);
        }
        CloseHandle(process_);
    }
    if (thread_)
        CloseHandle(thread_);

    child_stdin_write_ = nullptr;
    child_stdout_read_ = nullptr;
    process_ = nullptr;
    thread_ = nullptr;
#else
    if (child_stdin_write_ >= 0)
        close(child_stdin_write_);
    if (child_stdout_read_ >= 0)
        close(child_stdout_read_);
    if (pid_ > 0)
    {
        int status = 0;
        const auto wait_for_exit = [&](std::chrono::milliseconds timeout) {
            const auto deadline = std::chrono::steady_clock::now() + timeout;
            while (true)
            {
                const pid_t result = waitpid(pid_, &status, WNOHANG);
                if (result == pid_ || (result < 0 && errno == ECHILD))
                    return true;
                if (result < 0 && errno != EINTR)
                    return true;
                if (std::chrono::steady_clock::now() >= deadline)
                    return false;
                std::this_thread::sleep_for(std::chrono::milliseconds(20));
            }
        };
        if (!wait_for_exit(std::chrono::seconds(3)))
        {
            kill(pid_, SIGTERM);
            if (!wait_for_exit(std::chrono::seconds(1)))
            {
                kill(pid_, SIGKILL);
                while (waitpid(pid_, &status, 0) < 0 && errno == EINTR) {}
            }
        }
    }

    child_stdin_write_ = -1;
    child_stdout_read_ = -1;
    pid_ = -1;
#endif
    started_ = false;
}

std::vector<std::unique_ptr<UsiEngine>> initialize_engines(
    const std::vector<EngineConfig>& configs,
    const std::filesystem::path& app_dir,
    const UsiEngine::LogCallback& log)
{
    int total = 0;
    for (const auto& config : configs)
    {
        if (config.multi < 0 || config.multi > std::numeric_limits<int>::max() - total)
            throw std::runtime_error("invalid total engine count");
        total += config.multi;
    }

    log("[EngineInitStart] 0/" + std::to_string(total));

    std::vector<std::unique_ptr<UsiEngine>> engines;
    engines.reserve(static_cast<std::size_t>(total));

    std::vector<std::thread> ready_threads;
    ready_threads.reserve(static_cast<std::size_t>(total));

    std::atomic<int> ready{0};
    std::mutex error_mutex;
    std::exception_ptr first_error;
    // Join before captured locals and engine instances are destroyed, including
    // when starting a later engine throws.
    struct JoinReadyThreads {
        std::vector<std::thread>& threads;
        ~JoinReadyThreads() {
            for (auto& thread : threads)
                if (thread.joinable())
                    thread.join();
        }
    } join_ready_threads{ready_threads};

    int id = 0;
    for (const auto& config : configs)
    {
        for (int i = 0; i < config.multi; ++i)
        {
            log("  engine " + std::to_string(id + 1) + " , start .. path = " + config.path);
            auto engine = std::make_unique<UsiEngine>(id, config, app_dir);
            engine->start(log);
            auto* engine_ptr = engine.get();
            engines.push_back(std::move(engine));

            log("[EngineInitProgress] " + std::to_string(static_cast<int>(engines.size())) + "/" + std::to_string(total)
                + " ready=" + std::to_string(ready.load()));

            ready_threads.emplace_back([engine_ptr, log, total, &ready, &error_mutex, &first_error] {
                try
                {
                    engine_ptr->isready(log);
                    const int ready_count = ++ready;
                    log("[EngineReadyProgress] " + std::to_string(ready_count) + "/" + std::to_string(total));
                }
                catch (...)
                {
                    std::lock_guard<std::mutex> lock(error_mutex);
                    if (!first_error)
                        first_error = std::current_exception();
                }
            });

            ++id;
            std::this_thread::sleep_for(std::chrono::milliseconds(300));
        }
    }

    for (auto& thread : ready_threads)
        thread.join();

    if (first_error)
        std::rethrow_exception(first_error);

    log("[EngineInitDone] " + std::to_string(ready.load()) + "/" + std::to_string(total));
    return engines;
}

} // namespace bookminer
