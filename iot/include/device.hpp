#pragma once

#include <array>
#include <cstddef>
#include <cstdint>
#include <functional>

namespace iot {

constexpr char SERVICE_UUID[] = "6ef09201-2851-4dac-9237-187a6e82dfea";
constexpr char CONTROL_UUID[] = "6ef09202-2851-4dac-9237-187a6e82dfea";
constexpr char RESULT_UUID[] = "6ef09203-2851-4dac-9237-187a6e82dfea";
constexpr uint8_t PROTOCOL = 1;

enum class Quality : uint8_t { ok, contact_error, missing, signal_error };
enum class Fault : uint8_t { none, contact, missing, short_series, corrupted, out_of_range };
enum class Channel : uint8_t { pulse, temperature, both };
enum class Command : uint8_t { single = 1, repeat, configure, fixture, fault, start, stop, save, reset };

struct Settings {
    uint8_t window = 5;
    uint8_t period = 5;
    static bool valid(unsigned window, unsigned period);
};

constexpr size_t MAX_SAMPLES = 9;
struct Series {
    std::array<double, MAX_SAMPLES> data{};
    size_t count = 0;
    bool contact = true;
};

struct Reading {
    Quality quality;
    int value = 0;
};

struct PulseAnalysis {
    Reading reading;
    double median = 0;
};

struct TemperatureAnalysis {
    Reading reading;
    int64_t trimmed_sum = 0;
    size_t retained = 0;
};

struct Session {
    Series rr;
    Series temperature;
    PulseAnalysis pulse;
    TemperatureAnalysis surface;
};

using Random = std::function<uint32_t()>;
using Id = std::array<uint8_t, 14>;
using Packet = std::array<uint8_t, 20>;
using Status = std::array<uint8_t, 7>;

struct Action {
    bool accepted = false;
    bool measure = false;
    bool save = false;
};

PulseAnalysis analyze_pulse(const Series& rr, size_t expected);
TemperatureAnalysis analyze_temperature(const Series& temperatures, size_t expected);
Packet encode_session(const Id& id, const Session& session);
const char* quality_name(Quality quality);

class Device {
public:
    explicit Device(Settings persisted = {});
    Action apply_command(const uint8_t* bytes, size_t length, uint32_t now);
    bool due(uint32_t now);
    Session measure(const Random& random) const;
    Status status() const;
    Settings settings() const { return settings_; }

private:
    Settings settings_;
    uint8_t fixture_ = 0;
    Channel channel_ = Channel::pulse;
    Fault fault_ = Fault::none;
    bool running_ = false;
    uint32_t last_ = 0;
};

} // namespace iot
