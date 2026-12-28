#include "device.hpp"

#include <atomic>
#include <chrono>
#include <cmath>
#include <filesystem>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <mutex>
#include <random>
#include <sstream>
#include <string>
#include <system_error>
#include <thread>
#include <vector>

#ifdef _WIN32
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#endif

namespace {
using namespace iot;
using namespace std::chrono;

uint32_t tick() {
    return static_cast<uint32_t>(duration_cast<milliseconds>(steady_clock::now().time_since_epoch()).count());
}

Settings load_settings(const std::string& path) {
    std::ifstream file(path);
    unsigned window, period;
    std::string extra;
    if ((file >> window >> period) && !(file >> extra) && Settings::valid(window, period))
        return {uint8_t(window), uint8_t(period)};
    return {};
}

bool save_settings(const std::string& path, Settings config) {
    const auto pending = path + ".tmp";
    std::ofstream file(pending, std::ios::trunc);
    file << unsigned(config.window) << ' ' << unsigned(config.period) << '\n';
    file.close();
    if (!file) return false;
    std::error_code error;
    std::filesystem::rename(pending, path, error);
    return !error;
}

template <class Buffer>
std::string hex(const Buffer& bytes) {
    std::ostringstream text;
    text << std::hex << std::setfill('0');
    for (const auto byte : bytes) text << std::setw(2) << unsigned(byte);
    return text.str();
}

int digit(char value) {
    if (value >= '0' && value <= '9') return value - '0';
    if (value >= 'a' && value <= 'f') return value - 'a' + 10;
    return -1;
}

std::vector<uint8_t> read_hex(const std::string& line) {
    std::vector<uint8_t> bytes;
    if (line.empty() || line.size() > 6 || line.size() % 2) return bytes;
    for (size_t index = 0; index < line.size(); index += 2) {
        const int high = digit(line[index]);
        const int low = digit(line[index + 1]);
        if (high < 0 || low < 0) return {};
        bytes.push_back(static_cast<uint8_t>(high * 16 + low));
    }
    return bytes;
}

std::vector<uint8_t> parse_menu(const std::string& line) {
    static const std::pair<const char*, Command> single[] = {
        {"seans", Command::single}, {"povtor", Command::repeat}, {"start", Command::start},
        {"stop", Command::stop}, {"save", Command::save}, {"reset", Command::reset},
    };
    for (const auto& [name, command] : single)
        if (line == name) return {uint8_t(command)};

    std::istringstream input(line);
    std::string name, extra;
    unsigned first, second;
    if (!(input >> name >> first) || first > 255) return {};
    if (name == "mode" && !(input >> extra)) return {uint8_t(Command::fixture), uint8_t(first)};
    if (!(input >> second) || second > 255 || input >> extra) return {};
    if (name == "param") return {uint8_t(Command::configure), uint8_t(first), uint8_t(second)};
    if (name == "error") return {uint8_t(Command::fault), uint8_t(first), uint8_t(second)};
    return {};
}

void menu() {
    std::cout << "Модель ESP32 · синтетичні дані\n"
        "pokaz — параметри | param N секунди — вікно й період\n"
        "mode 0–8 — звичайний режим, приклад N або контрольні серії\n"
        "error канал режим — канали 0:пульс 1:поверхня 2:обидва\n"
        "Режими 0:без помилки 1:контакт 2:пропуск 3:мало відліків 4:збій 5:за межами\n"
        "seans | povtor | start | stop | save | reset | exit\n";
}

void show_status(const Status& status) {
    std::cout << "N=" << unsigned(status[1]) << ", період=" << unsigned(status[2])
              << " с, серія=" << unsigned(status[3]) << ", канал=" << unsigned(status[4])
              << ", помилка=" << unsigned(status[5]) << ", автоматично="
              << (status[6] ? "так" : "ні") << '\n';
}

void show_series(std::ostream& out, const Series& series, double scale) {
    out << '[';
    for (size_t index = 0; index < series.count; ++index) {
        if (index) out << ", ";
        if (std::isfinite(series.data[index])) out << series.data[index] / scale;
        else out << "збій";
    }
    out << ']';
}

void explain(std::ostream& out, const Id& id, const Session& session) {
    out << "Сеанс " << hex(id) << " · esp32_sim\nRR, мс ";
    show_series(out, session.rr, 1);
    if (session.pulse.median) out << "; 60000 / " << session.pulse.median;
    out << " → ";
    if (session.pulse.reading.quality == Quality::ok) out << session.pulse.reading.value << " уд/хв";
    else out << "null";
    out << " (" << quality_name(session.pulse.reading.quality) << ")\nТемпература поверхні, °C ";
    show_series(out, session.temperature, 10);
    if (session.surface.retained)
        out << "; сума без крайніх " << session.surface.trimmed_sum / 10.0 << " / " << session.surface.retained;
    out << " → ";
    if (session.surface.reading.quality == Quality::ok)
        out << std::fixed << std::setprecision(1) << session.surface.reading.value / 10.0 << " °C" << std::defaultfloat << std::setprecision(6);
    else out << "null";
    out << " (" << quality_name(session.surface.reading.quality) << ")\n" << std::flush;
}

} // namespace

int main(int argc, char** argv) {
    const bool bridge = argc > 1 && std::string(argv[1]) == "--bridge";
#ifdef _WIN32
    DWORD console_mode;
    UINT original_output_cp = 0;
    // A Windows console normally interprets narrow output in its current code page.
    if (!bridge && GetConsoleMode(GetStdHandle(STD_OUTPUT_HANDLE), &console_mode)) {
        original_output_cp = GetConsoleOutputCP();
        SetConsoleOutputCP(CP_UTF8);
    }
#endif
    const auto path_index = bridge ? 2 : 1;
    const std::string path = argc > path_index ? argv[path_index] : "/state/settings.cfg";
    Device device(load_settings(path));
    std::mutex mutex;
    std::atomic<bool> exit{false};
    std::random_device entropy;
    std::mt19937 samples(entropy());

    auto measure = [&] {
        const auto session = device.measure([&] { return samples(); });
        Id id;
        for (auto& byte : id) byte = uint8_t(entropy());
        explain(bridge ? std::cerr : std::cout, id, session);
        if (bridge) std::cout << "P " << hex(encode_session(id, session)) << std::endl;
    };
    if (!bridge) menu();
    std::thread timer([&] {
        while (!exit) {
            std::this_thread::sleep_for(milliseconds(10));
            const std::lock_guard<std::mutex> lock(mutex);
            if (device.due(tick())) measure();
        }
    });

    std::string line;
    while (std::getline(std::cin, line) && line != "exit") {
        if (!line.empty() && line.back() == '\r') line.pop_back();
        if (line == "exit") break;
        const std::lock_guard<std::mutex> lock(mutex);
        if (line == "pokaz" || (bridge && line == "status")) {
            if (bridge) std::cout << "S " << hex(device.status()) << std::endl;
            else show_status(device.status());
            continue;
        }
        const auto bytes = bridge ? read_hex(line) : parse_menu(line);
        const auto action = device.apply_command(bytes.data(), bytes.size(), tick());
        const bool accepted = action.accepted && (!action.save || save_settings(path, device.settings()));
        if (bridge) std::cout << (accepted ? "A 1" : "A 0") << std::endl;
        else if (accepted) show_status(device.status());
        else std::cout << "Відхилено команду або не вдалося записати файл.\n";
        if (action.measure) measure();
    }
    exit = true;
    timer.join();
#ifdef _WIN32
    if (original_output_cp != 0) {
        std::cout.flush();
        SetConsoleOutputCP(original_output_cp);
    }
#endif
}
