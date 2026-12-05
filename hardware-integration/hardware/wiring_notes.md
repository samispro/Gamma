# GridGuard 3.3 V Logic & 12 V DC Wiring Notes

## 1. Dual-Rail Power & Grounding Topology

GridGuard separates high-current `12 V DC` loads from sensitive `3.3 V` / `5 V` control electronics:

1. **12 V DC Load Rail**:
   - Powered by a regulated `12 V DC` bench supply rated `>= 15 A` (minimum `120 W` continuous + inductive motor inrush headroom).
   - Feeds the master E-stop switch, main `12 A` fuse, and individual channel blade fuses before entering each INA219 `VIN+`.
2. **Logic & Relay Coil Supply (`5 V` / `3.3 V`)**:
   - ESP32 DevKit powered via USB `5 V` or an isolated `12 V -> 5 V` buck converter (`>= 2 A`), feeding its onboard `3.3 V` LDO.
   - All sensors (**4× INA219**, **MPU6050**, **DS18B20**) must be powered strictly from **`3.3 V`**, never `5 V`, so I2C and 1-Wire pull-ups never exceed ESP32 `3.3 V` GPIO limits.
3. **Star Grounding**:
   - Tie `12 V DC` negative return, relay power ground, and ESP32 `GND` together at a single star-ground bus bar next to the power supply.
   - Do **not** daisy-chain motor negative return through the breadboard or sensor ground rails; commutator spikes will corrupt I2C reads and brown out the ESP32.

## 2. Opto-Isolated Relay Wiring (`JD-VCC`)

- Remove the `VCC`–`JD-VCC` jumper on the 4-channel optocoupler relay module.
- Connect `JD-VCC` and module `GND` to a dedicated `5 V` coil supply (separate from the ESP32 `3.3 V` regulator).
- Connect relay board logic `VCC` to ESP32 **`3.3 V`** and `IN1..IN4` to `GPIO 25, 26, 27, 33` (`ACTIVE_LOW`).
- Add `10 kΩ` pull-up resistors from `IN1..IN4` to `3.3 V` so relays remain de-energized whenever the ESP32 is in reset or reflashing.

## 3. High-Side INA219 Measurement & Shunt Sizing

Each INA219 is wired in series on the `12 V+` high side:

`12 V Bus` -> `Channel Fuse` -> `INA219 VIN+` -> `[Shunt]` -> `INA219 VIN-` -> `Relay COM` -> `Relay NO` -> `Load (+)` -> `Load (-)` -> `12 V Star GND`

> **CRITICAL SHUNT SIZING NOTE (`0.1 Ω` vs `0.05 Ω`)**:
> Standard off-the-shelf INA219 breakout modules ship with a **`0.1 Ω`** shunt resistor, whose `±320 mV` shunt ADC clips at **`±3.2 A`**.
> - `load_1` (`2.5 A`, trip `2.875 A`) and `load_4` (`2.0 A`, trip `2.30 A`) fit within a stock `0.1 Ω` shunt (`INA219_SCALE_LOAD_1 = 1.0f`, `INA219_SCALE_LOAD_4 = 1.0f`).
> - `load_2` (`4.0 A`, trip `4.60 A`) and `load_3` (`3.5 A`, trip `4.025 A`) **exceed `3.2 A`**. Replace their `0.1 Ω` SMD shunts with **`0.05 Ω` (1%, `>= 2 W`)** shunts (increasing full-scale range to **`6.4 A`**) and set `-DINA219_SCALE_LOAD_2=2.0f -DINA219_SCALE_LOAD_3=2.0f` in `platformio.ini` or `include/config.h`.

## 4. Flyback Diodes & Inductive Noise Suppression

- Place a reverse-biased flyback diode (`1N5408` or `1N5822`, cathode to `12 V+`, anode to `GND`) directly across the terminals of `load_1` (`Cooling Fan`) and `load_2` (`Primary Motor`) to clamp inductive turn-off voltage spikes when relays open.
- Add a `100 nF` ceramic capacitor + `470 µF / 25 V` electrolytic capacitor across the motor power terminals (after the relay) to attenuate brush/commutator EMI.
- Keep `SDA`/`SCL` (`GPIO 21/22`) and `ONEWIRE_DQ` (`GPIO 4`) physically routed away from `12 V` motor and heater power leads.

## 5. I2C & OneWire Pull-Up Budgeting

- Most INA219 and MPU6050 breakout boards include onboard `10 kΩ` pull-ups to `VCC`. Five boards in parallel give `10 kΩ / 5 = 2.0 kΩ` effective pull-up at `3.3 V` (`~1.65 mA` sink current), which is safe for `400 kHz` I2C on ESP32.
- If a module uses stronger `2.2 kΩ` pull-ups, desolder the extra pull-up resistors on 3 of the 4 INA219 boards so total parallel pull-up stays between `2.2 kΩ` and `4.7 kΩ`.
- Install a single external `4.7 kΩ` pull-up resistor between `GPIO 4` (`ONEWIRE_DQ`) and `3.3 V`.
