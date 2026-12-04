# GridGuard ESP32 Pin Sheet

Target MCU: **ESP32-WROOM-32 (`esp32dev`)** — `3.3 V` GPIO logic level (5 V-tolerant inputs are **NOT** supported).

## 1. GPIO Pin Map

| ESP32 GPIO | Signal | Direction | Connected Hardware | Electrical Notes |
|---|---|---|---|---|
| `GPIO 25` | `RELAY_LOAD_1` | Output | `load_1` (`Cooling Fan`, Priority 1, Critical) | Active-LOW (`RELAY_ACTIVE_LOW=1`); `10 kΩ` pull-up to `3.3 V` |
| `GPIO 26` | `RELAY_LOAD_2` | Output | `load_2` (`Primary Motor`, Priority 2, Sheddable) | Active-LOW (`RELAY_ACTIVE_LOW=1`); `10 kΩ` pull-up to `3.3 V` |
| `GPIO 27` | `RELAY_LOAD_3` | Output | `load_3` (`Aux Heater`, Priority 3, Sheddable) | Active-LOW (`RELAY_ACTIVE_LOW=1`); `10 kΩ` pull-up to `3.3 V` |
| `GPIO 33` | `RELAY_LOAD_4` | Output | `load_4` (`Workshop Lamp`, Priority 4, Sheddable) | Active-LOW (`RELAY_ACTIVE_LOW=1`); `10 kΩ` pull-up to `3.3 V` |
| `GPIO 21` | `I2C_SDA` | Bidir (OD) | 4× INA219 + 1× MPU6050 | `400 kHz` I2C bus; `3.3 V` pull-up (`2.2–4.7 kΩ` effective) |
| `GPIO 22` | `I2C_SCL` | Output (OD) | 4× INA219 + 1× MPU6050 | `400 kHz` I2C bus; `3.3 V` pull-up (`2.2–4.7 kΩ` effective) |
| `GPIO 4` | `ONEWIRE_DQ` | Bidir (OD) | DS18B20 Temperature Probe | External `4.7 kΩ` pull-up to `3.3 V` (non-blocking 12-bit mode) |

## 2. I2C Address Map (`SDA=21`, `SCL=22`)

| I2C Address (7-bit) | Device | Channel / Role | Address Pin Configuration |
|---|---|---|---|
| `0x40` | INA219 #1 | `load_1` (`Cooling Fan`, max `2.5 A`, cutoff `2.875 A`) | `A1 = GND`, `A0 = GND` (default) |
| `0x41` | INA219 #2 | `load_2` (`Primary Motor`, max `4.0 A`, cutoff `4.600 A`) | `A1 = GND`, `A0 = VS+` (bridge `A0`) |
| `0x44` | INA219 #3 | `load_3` (`Aux Heater`, max `3.5 A`, cutoff `4.025 A`) | `A1 = VS+`, `A0 = GND` (bridge `A1`) |
| `0x45` | INA219 #4 | `load_4` (`Workshop Lamp`, max `2.0 A`, cutoff `2.300 A`) | `A1 = VS+`, `A0 = VS+` (bridge `A1 + A0`) |
| `0x68` | MPU6050 | 3-axis accelerometer (`800 Hz`, 256-sample FFT) | `AD0 = GND` |

No address collisions exist across the 5 I2C devices.

## 3. Strapping & Input-Only Pin Safety

- **Avoided boot-strapping pins (`GPIO 0, 2, 5, 12, 15`) on relay outputs**: Ensures flash boot mode, flash voltage (`GPIO 12` = `MTDI`), and ROM boot logs never pulse a `12 V` relay coil during power-on or reset.
- **Avoided input-only pins (`GPIO 34–39`)**: `GPIO 33` is a full output-capable RTC/digital pin, unlike `GPIO 34–39`.
- **Safe boot sequence in `setup()`**: Firmware pre-writes the inactive level (`HIGH` when `RELAY_ACTIVE_LOW=1`) to each relay pin **before** calling `pinMode(pin, OUTPUT)`. External `10 kΩ` pull-ups to `3.3 V` hold optocoupler inputs OFF while GPIOs are high-impedance during reset.
- **`GPIO 4` (DS18B20)**: Although `GPIO 4` shares `ADC2_CH0`, DS18B20 uses digital 1-Wire signaling (not ADC2), so Wi-Fi operation does not interfere with temperature sampling.
