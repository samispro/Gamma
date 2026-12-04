# GridGuard Fault-Rig Safety & Operating Procedures

This document defines mandatory bench-safety controls and test procedures for operating the GridGuard `12 V DC` fault rig.

## 1. Mandatory Hardware Safeguards

1. **Physical Emergency Stop (E-Stop)**:
   - Wire a latching mushroom-head E-stop switch (`>= 20 A DC` rated) in series with the main `12 V DC` positive feed before the distribution block.
   - Pressing the E-stop must immediately de-energize all 4 loads independently of the ESP32 or relay board.
2. **Overcurrent Fusing (Secondary Hardware Protection)**:
   - Main `12 V` feeder: `12 A` fast-blow automotive blade fuse.
   - `load_1` (`Cooling Fan`): `4 A` inline blade fuse.
   - `load_2` (`Primary Motor`): `5 A` inline blade fuse.
   - `load_3` (`Aux Heater`): `5 A` inline blade fuse.
   - `load_4` (`Workshop Lamp`): `3 A` inline blade fuse.
   - Never bypass fuses or rely solely on software cutoffs during initial bring-up.
3. **Rotating Machinery Guarding (`load_2` Motor)**:
   - Enclose the `Primary Motor` coupling and eccentric imbalance mass inside a transparent polycarbonate shroud (`>= 3 mm` thick) bolted to the test baseplate.
   - Wear safety glasses whenever the motor is energized; verify set-screw torque on any imbalance collar before powering on.
4. **Thermal & Heater Containment (`load_3` Aux Heater)**:
   - Mount the resistive heater element on a non-flammable aluminum heatsink block with ceramic standoffs.
   - Secure the DS18B20 probe to the heatsink using thermal paste and Kapton tape, routed clear of bare terminals and hot surfaces.
   - Keep flammable materials (`paper`, `cardboard`, `loose jumper wires`) outside a `30 cm` perimeter.

## 2. Pre-Energize Checklist

- [ ] Master `12 V` E-stop verified OPEN before connecting bench PSU.
- [ ] All inline fuses seated with correct ratings (`12 A` main, `4/5/5/3 A` branch).
- [ ] Star ground continuity verified; `12 V` rail isolated from `3.3 V` / `GPIO` pins (`> 1 MΩ` resistance check with PSU off).
- [ ] Flyback diodes installed across `load_1` fan and `load_2` motor with correct polarity (cathode to `+`).
- [ ] `0.05 Ω` shunts verified on `load_2` and `load_3` INA219 channels if testing `> 3.2 A`.
- [ ] Protective polycarbonate shroud latched over `load_2` rotor.
- [ ] ESP32 flashed and serial monitor confirmed idle calibration passed with all 4 relays OFF at boot.

## 3. Controlled Fault-Injection Test Procedures

### A. Over-Current Cutoff Test (`> 1.15×` per-load or `>= 10.0 A` bus)
- **Do NOT short-circuit `12 V` leads with bare wire.**
- Use a programmable DC electronic load or switched power-resistor bank (`>= 50 W` wirewound) wired in parallel with the target load to step current cleanly past `1.15 × max_current_a` (e.g. `> 2.875 A` on `load_1`, `> 4.60 A` on `load_2`).
- Confirm the target relay opens immediately, `oc_latched` blocks remote `restore_load` (`ack.status == "local_safety_override"`), and `local_safety.tripped` becomes `true`.

### B. Rotor Imbalance Vibration Test
- Power down via E-stop, attach the calibrated imbalance mass inside the shroud, close and latch the shroud, then re-energize.
- Verify MPU6050 `800 Hz` telemetry reports elevated `rms_g`, `peak_g`, and a clear `dominant_freq_hz` matching shaft RPM (`Hz = RPM / 60`).

### C. Over-Temperature Cutoff Test (`>= 75.0 °C`)
- Energize `load_3` (`Aux Heater`) or apply a controlled hot-air source to the DS18B20 thermal block until `temperature_c >= 75.0 °C`.
- Confirm **all 4 relays** (`load_1..load_4`) drop out autonomously, even with Wi-Fi and MQTT disconnected.
- Allow block to cool below `70.0 °C` (`5.0 °C` hysteresis) before issuing `restore_load`.

### D. Communication-Loss Safe State Test (`> 30,000 ms`)
- Unplug the MQTT broker Ethernet cable or stop the Mosquitto container while loads are energized.
- Confirm telemetry snapshots continue buffering in ESP32 RAM (`RingBuffer` capacity `150`).
- Verify that immediately after `30,000 ms` without broker contact, `load_3` (`Aux Heater`) and `load_4` (`Workshop Lamp`) shed automatically (`comm_loss_shed`), `load_1` (`Cooling Fan`) stays ON, and `load_2` preserves its pre-loss state.
- Restore broker connectivity and verify buffered snapshots flush FIFO with `"buffered": true`.

## 4. Fault Lockout & Re-Arm Procedure

1. Press E-stop and resolve the physical cause (overload, shorted load, overheated element, loose rotor mass).
2. Inspect branch fuses and wiring insulation.
3. Release E-stop and clear latched local hardware faults via serial console (`'c'` at `115200` baud) or controlled ESP32 reset.
4. Re-energize loads intentionally via `restore_load` commands from the operator console.
