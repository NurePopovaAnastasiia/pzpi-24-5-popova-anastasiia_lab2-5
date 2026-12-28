#include "device.hpp"

#include <algorithm>
#include <cassert>
#include <initializer_list>
#include <iostream>
#include <limits>

using namespace iot;

Series series(std::initializer_list<double> values, bool contact = true) {
    Series data;
    data.contact = contact;
    data.count = values.size();
    std::copy(values.begin(), values.end(), data.data.begin());
    return data;
}

Action issue(Device& model, std::initializer_list<uint8_t> command, uint32_t time = 0) {
    return model.apply_command(command.begin(), command.size(), time);
}

int main() {
    Device device;
    constexpr int pulse[] = {70, 72, 74, 90, 0, 0, 72};
    constexpr int temperature[] = {320, 325, 330, 336, 325, 325, 0};
    constexpr Quality pulse_quality[] = {Quality::ok, Quality::ok, Quality::ok, Quality::ok,
        Quality::contact_error, Quality::signal_error, Quality::ok};
    for (uint8_t index = 0; index < 7; ++index) {
        assert(issue(device, {4, uint8_t(index + 2)}).accepted);
        const auto run = device.measure([] { return 0; });
        assert(run.pulse.reading.quality == pulse_quality[index]);
        assert(run.pulse.reading.value == pulse[index]);
        assert(run.surface.reading.quality == (index == 6 ? Quality::missing : Quality::ok));
        assert(run.surface.reading.value == temperature[index]);
        if (index == 1) {
            assert(run.pulse.median == 834);
            assert(run.surface.trimmed_sum == 975 && run.surface.retained == 3);
        }
    }

    assert(issue(device, {4, 1}).accepted);
    assert(issue(device, {3, 3, 1}).accepted);
    auto run = device.measure([] { return 0; });
    assert(run.pulse.reading.value == 74 && run.surface.reading.value == 321);
    assert(!issue(device, {3, 4, 15}).accepted && !issue(device, {3, 7, 0}).accepted);
    assert(device.settings().window == 3 && device.settings().period == 1);
    assert(issue(device, {3, 5, 2}).accepted);
    run = device.measure([] { return 0; });
    assert(run.pulse.reading.value == 73 && run.surface.reading.value == 322);
    assert(issue(device, {6}, 100).accepted && !device.due(2099) && device.due(2100));
    assert(issue(device, {3, 7, 1}, 2100).accepted && !device.due(3099) && device.due(3100));
    assert(issue(device, {7}, 3150).accepted && !device.due(9999));
    assert(issue(device, {6}, UINT32_MAX - 500).accepted && device.due(500));
    assert(issue(device, {8}).save && issue(device, {9}).save);
    assert(device.settings().window == 5 && device.settings().period == 5 && !device.due(9999999));
    assert(Device({4, 0}).settings().period == 5);
    assert(issue(device, {1}).measure && issue(device, {2}).measure);
    assert(!issue(device, {1, 0}).accepted && !issue(device, {4, 9}).accepted);

    assert(analyze_pulse(series({}, false), 5).reading.quality == Quality::contact_error);
    assert(analyze_pulse(series({}), 5).reading.quality == Quality::missing);
    assert(analyze_pulse(series({800, 810}), 5).reading.quality == Quality::signal_error);
    assert(analyze_pulse(series({800, 0, 810}), 3).reading.quality == Quality::signal_error);
    assert(analyze_pulse(series({800, -1, 810}), 3).reading.quality == Quality::signal_error);
    const auto infinity = std::numeric_limits<double>::infinity();
    assert(analyze_pulse(series({800, infinity, 810}), 3).reading.quality == Quality::signal_error);
    assert(analyze_pulse(series({200, 200, 200}), 3).reading.value == 300);
    assert(analyze_pulse(series({60000, 60000, 60000}), 3).reading.value == 1);
    assert(analyze_pulse(series({199, 199, 199}), 3).reading.quality == Quality::signal_error);
    assert(analyze_pulse(series({1e-310, 1e-310, 1e-310}), 3).reading.quality == Quality::signal_error);

    const auto duplicate = analyze_temperature(series({320, 320, 330, 340, 340}), 5);
    assert(duplicate.trimmed_sum == 990 && duplicate.retained == 3 && duplicate.reading.value == 330);
    assert(analyze_temperature(series({-100, -100, -100}), 3).reading.value == -100);
    assert(analyze_temperature(series({600, 600, 600}), 3).reading.value == 600);
    assert(analyze_temperature(series({601, 601, 601}), 3).reading.quality == Quality::signal_error);
    assert(analyze_temperature(series({310, infinity, 320}), 3).reading.quality == Quality::signal_error);
    assert(analyze_temperature(series({310, 1e50, 320}), 3).reading.quality == Quality::signal_error);
    assert(analyze_temperature(series({10, 10, 10, 11, 12}), 5).reading.value == 10);
    assert(analyze_temperature(series({-12, -11, -11, -10, -10}), 5).reading.value == -11);

    assert(issue(device, {5, 0, 5}).accepted);
    run = device.measure([] { return 0; });
    assert(run.pulse.reading.quality == Quality::signal_error && run.surface.reading.quality == Quality::ok);
    Id id{};
    id.back() = 99;
    const auto packet = encode_session(id, run);
    assert(packet.size() == 20 && packet[0] == 1 && packet[14] == 99 && packet[15] == 3);
    assert(packet[16] == 0 && packet[17] == 0 && packet[18] == 66 && packet[19] == 1);
    std::cout << "C++: контрольні серії, крайні значення, якість, налаштування, таймер і пакет пройшли.\n";
}
