#include "device.hpp"

#include <algorithm>
#include <cmath>
#include <limits>

namespace iot {
namespace {

Quality series_quality(const Series& series, size_t expected) {
    if (!series.contact) return Quality::contact_error;
    if (series.count == 0) return Quality::missing;
    if (series.count < expected || series.count > MAX_SAMPLES ||
        series.count < 3 || series.count % 2 == 0) return Quality::signal_error;
    return Quality::ok;
}

void apply_fault(Series& series, Fault fault, double extreme) {
    switch (fault) {
    case Fault::none: break;
    case Fault::contact: series.contact = false; break;
    case Fault::missing: series.count = 0; break;
    case Fault::short_series: series.count = 2; break;
    case Fault::corrupted: series.data[0] = std::numeric_limits<double>::quiet_NaN(); break;
    case Fault::out_of_range: series.data.fill(extreme); break;
    }
}

// Перший рядок демонструє зміну N. Наступні чотири є контрольними серіями.
constexpr int RR[][MAX_SAMPLES] = {
    {800, 810, 820, 830, 840, 850, 860, 870, 880},
    {855, 860, 857, 858, 856, 859, 854, 861, 853},
    {830, 835, 833, 834, 1200, 831, 832, 836, 837},
    {810, 811, 812, 809, 814, 813, 808, 815, 807},
    {665, 669, 666, 667, 668, 664, 670, 663, 671},
};
constexpr int TEMPERATURE[][MAX_SAMPLES] = {
    {320, 321, 322, 323, 324, 325, 326, 327, 328},
    {318, 321, 320, 322, 319, 323, 317, 324, 316},
    {323, 324, 325, 326, 380, 322, 327, 321, 328},
    {331, 328, 332, 330, 329, 333, 327, 334, 326},
    {334, 337, 336, 338, 335, 333, 339, 332, 340},
};

void put_value(Packet& packet, size_t offset, Reading reading) {
    const auto wire = static_cast<uint16_t>(reading.quality == Quality::ok ? reading.value : 0);
    packet[offset] = static_cast<uint8_t>(wire);
    packet[offset + 1] = static_cast<uint8_t>(wire >> 8);
}

} // namespace

bool Settings::valid(unsigned window, unsigned period) {
    return window >= 3 && window <= 9 && window % 2 == 1 && period >= 1 && period <= 60;
}

PulseAnalysis analyze_pulse(const Series& rr, size_t expected) {
    const auto quality = series_quality(rr, expected);
    if (quality != Quality::ok) return {{quality}, 0};
    auto sorted = rr.data;
    const auto end = sorted.begin() + rr.count;
    if (std::any_of(sorted.begin(), end, [](double value) {
            return !std::isfinite(value) || value <= 0;
        })) return {{Quality::signal_error}, 0};

    std::sort(sorted.begin(), end);
    const auto median = sorted[rr.count / 2];
    const auto pulse = std::round(60000.0 / median);
    if (!std::isfinite(pulse) || pulse < 1 || pulse > 300)
        return {{Quality::signal_error}, median};
    return {{Quality::ok, static_cast<int>(pulse)}, median};
}

TemperatureAnalysis analyze_temperature(const Series& temperatures, size_t expected) {
    const auto quality = series_quality(temperatures, expected);
    if (quality != Quality::ok) return {{quality}, 0, 0};
    int64_t sum = 0;
    int32_t minimum = std::numeric_limits<int32_t>::max();
    int32_t maximum = std::numeric_limits<int32_t>::min();
    for (size_t index = 0; index < temperatures.count; ++index) {
        const auto sample = temperatures.data[index];
        if (!std::isfinite(sample) || sample != std::trunc(sample) ||
            sample < std::numeric_limits<int32_t>::min() ||
            sample > std::numeric_limits<int32_t>::max()) return {{Quality::signal_error}, 0, 0};
        const auto value = static_cast<int32_t>(sample);
        sum += value;
        minimum = std::min(minimum, value);
        maximum = std::max(maximum, value);
    }
    const int64_t trimmed = sum - minimum - maximum;
    const auto retained = temperatures.count - 2;
    const auto divisor = static_cast<int64_t>(retained);
    const auto rounded = (trimmed < 0 ? -1 : 1) * ((std::abs(trimmed) + divisor / 2) / divisor);
    if (rounded < -100 || rounded > 600) return {{Quality::signal_error}, trimmed, retained};
    return {{Quality::ok, static_cast<int>(rounded)}, trimmed, retained};
}

Packet encode_session(const Id& id, const Session& session) {
    Packet packet{};
    packet[0] = PROTOCOL;
    std::copy(id.begin(), id.end(), packet.begin() + 1);
    packet[15] = static_cast<uint8_t>(session.pulse.reading.quality) |
                 (static_cast<uint8_t>(session.surface.reading.quality) << 4);
    put_value(packet, 16, session.pulse.reading);
    put_value(packet, 18, session.surface.reading);
    return packet;
}

const char* quality_name(Quality quality) {
    constexpr const char* names[] = {"ok", "contact_error", "missing", "signal_error"};
    return names[static_cast<uint8_t>(quality)];
}

Device::Device(Settings persisted) {
    if (Settings::valid(persisted.window, persisted.period)) settings_ = persisted;
}

Action Device::apply_command(const uint8_t* bytes, size_t length, uint32_t now) {
    if (length == 0) return {};
    const auto command = static_cast<Command>(bytes[0]);
    switch (command) {
    case Command::configure:
        if (length != 3 || !Settings::valid(bytes[1], bytes[2])) return {};
        settings_ = {bytes[1], bytes[2]};
        last_ = now;
        return {true};
    case Command::fixture:
        if (length != 2 || bytes[1] > 8) return {};
        fixture_ = bytes[1];
        return {true};
    case Command::fault:
        if (length != 3 || bytes[1] > uint8_t(Channel::both) ||
            bytes[2] > uint8_t(Fault::out_of_range)) return {};
        channel_ = static_cast<Channel>(bytes[1]);
        fault_ = static_cast<Fault>(bytes[2]);
        return {true};
    default: break;
    }
    if (length != 1) return {};
    switch (command) {
    case Command::single:
    case Command::repeat: return {true, true};
    case Command::start:
        running_ = true;
        last_ = now;
        return {true};
    case Command::stop:
        running_ = false;
        return {true};
    case Command::save: return {true, false, true};
    case Command::reset:
        *this = Device{};
        return {true, false, true};
    default: return {};
    }
}

bool Device::due(uint32_t now) {
    if (!running_ || now - last_ < uint32_t(settings_.period) * 1000) return false;
    last_ = now;
    return true;
}

Session Device::measure(const Random& random) const {
    Session result{};
    result.rr.count = result.temperature.count = settings_.window;
    for (size_t index = 0; index < settings_.window; ++index) {
        if (fixture_ == 0) {
            result.rr.data[index] = 810 + random() % 31;
            result.temperature.data[index] = 322 + random() % 9;
        } else {
            const size_t sample = fixture_ <= 5 ? fixture_ - 1 : 2;
            result.rr.data[index] = RR[sample][index];
            result.temperature.data[index] = TEMPERATURE[sample][index];
        }
    }
    if (fixture_ == 6) apply_fault(result.rr, Fault::contact, 100);
    if (fixture_ == 7) apply_fault(result.rr, Fault::corrupted, 100);
    if (fixture_ == 8) apply_fault(result.temperature, Fault::missing, 700);
    if (channel_ != Channel::temperature) apply_fault(result.rr, fault_, 100);
    if (channel_ != Channel::pulse) apply_fault(result.temperature, fault_, 700);
    result.pulse = analyze_pulse(result.rr, settings_.window);
    result.surface = analyze_temperature(result.temperature, settings_.window);
    return result;
}

Status Device::status() const {
    return {PROTOCOL, settings_.window, settings_.period, fixture_, uint8_t(channel_),
            uint8_t(fault_), uint8_t(running_)};
}

} // namespace iot
