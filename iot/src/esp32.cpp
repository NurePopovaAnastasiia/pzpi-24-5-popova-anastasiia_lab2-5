#include <Arduino.h>
#include <BLE2902.h>
#include <BLEDevice.h>
#include <Preferences.h>
#include <esp_system.h>
#include <freertos/queue.h>

#include <algorithm>
#include <atomic>

#include "device.hpp"

namespace {
struct PendingCommand {
    uint8_t length;
    uint8_t bytes[3];
};

iot::Device model;
Preferences preferences;
bool have_preferences = false;
QueueHandle_t commands;
BLECharacteristic* control;
BLECharacteristic* result;
std::atomic<bool> advertise_again{false};

class ControlCallbacks : public BLECharacteristicCallbacks {
    void onWrite(BLECharacteristic* characteristic) override {
        const auto payload = characteristic->getValue();
        if (payload.empty() || payload.size() > 3) return;
        PendingCommand command{};
        command.length = payload.size();
        std::copy(payload.begin(), payload.end(), command.bytes);
        if (xQueueSend(commands, &command, 0) != pdTRUE) Serial.println("Control queue full");
    }
};

class ConnectionCallbacks : public BLEServerCallbacks {
    void onDisconnect(BLEServer*) override { advertise_again = true; }
};

void refresh_status() {
    auto status = model.status();
    control->setValue(status.data(), status.size());
}

void send_session() {
    const auto session = model.measure([] { return esp_random(); });
    iot::Id id;
    esp_fill_random(id.data(), id.size());
    auto packet = iot::encode_session(id, session);
    result->setValue(packet.data(), packet.size());
    result->notify();
}
} // namespace

void setup() {
    Serial.begin(115200);
    have_preferences = preferences.begin("lab4-iot");
    if (have_preferences) {
        const auto stored = preferences.getUShort("settings", 0);
        model = iot::Device({uint8_t(stored >> 8), uint8_t(stored)});
    }
    commands = xQueueCreate(8, sizeof(PendingCommand));
    if (!commands) {
        Serial.println("Control allocation failed");
        return;
    }
    BLEDevice::init("Lab4 ESP32");
    auto* server = BLEDevice::createServer();
    server->setCallbacks(new ConnectionCallbacks());
    auto* service = server->createService(iot::SERVICE_UUID);
    control = service->createCharacteristic(iot::CONTROL_UUID,
        BLECharacteristic::PROPERTY_READ | BLECharacteristic::PROPERTY_WRITE);
    control->setCallbacks(new ControlCallbacks());
    result = service->createCharacteristic(iot::RESULT_UUID, BLECharacteristic::PROPERTY_NOTIFY);
    result->addDescriptor(new BLE2902());
    refresh_status();
    service->start();
    auto* advertising = BLEDevice::getAdvertising();
    advertising->addServiceUUID(iot::SERVICE_UUID);
    advertising->setScanResponse(true);
    advertising->start();
    Serial.println("Lab4 ESP32: BLE ready");
}

void loop() {
    if (!commands) { delay(100); return; }
    if (advertise_again.exchange(false)) BLEDevice::startAdvertising();

    PendingCommand command;
    while (xQueueReceive(commands, &command, 0) == pdTRUE) {
        const auto action = model.apply_command(command.bytes, command.length, millis());
        if (!action.accepted) { Serial.println("Rejected command"); continue; }
        if (action.save) {
            const auto cfg = model.settings();
            if (!have_preferences || !preferences.putUShort("settings", (cfg.window << 8) | cfg.period))
                Serial.println("Settings save failed");
        }
        refresh_status();
        if (action.measure) send_session();
    }
    if (model.due(millis())) send_session();
    delay(5);
}
