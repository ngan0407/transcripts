# Quartr on an Android emulator: one-time setup (Windows)

The transcript engine reads what the Quartr app shows on screen (approved by Quartr Support for your account,
30 Nov 2026, personal non-commercial research). You do every sign-in yourself; the engine never types
passwords and never touches the app's internals.

## 1. Turn on virtualisation (5 min)
1. Open **Task Manager → Performance → CPU** and check *Virtualization: Enabled*. If it says Disabled, restart into
   the BIOS/UEFI (usually F2 or Del at boot), enable *Intel VT-x* / *AMD-V (SVM)*, save and restart.
2. Press **Win**, type *Turn Windows features on or off*, tick **Windows Hypervisor Platform**, OK, restart.

## 2. Install Android Studio and create the emulator (20 min)
1. Download Android Studio from https://developer.android.com/studio and install it with the default options
   (it installs the Android SDK, the emulator and the platform-tools).
2. Open Android Studio → **More Actions → Virtual Device Manager → Create device**.
3. Pick **Pixel 7** (or any phone) → Next. Choose a system image whose *Target* says **Google Play**
   (e.g. *Android 14.0 (Google Play)*), download it, Next → name it `quartr` → Finish.
4. Start it with the ▶ button. Leave its window size as it is from now on.

## 3. Install and sign in to Quartr (you, 5 min)
1. In the emulator open **Play Store**, sign in with your Google account.
2. Install **Quartr**, open it and sign in to your Quartr account. Leave it on the home screen.

## 4. Command-line tools (5 min)
1. Add platform-tools to PATH: Win → *Edit the system environment variables* → Environment Variables →
   *Path* (your user) → New → `E:\Android\Sdk\platform-tools` (the SDK was moved to E: on 30 Nov) → OK. Open a new Command Prompt and
   check that `adb devices` lists `emulator-5554   device`.
2. In `E:\Claude_Projects\Transcripts`: `python -m pip install -r requirements.txt` (adds `uiautomator2`).

## 5. Tell Claude "Quartr ready"
Claude then runs, through the desk: `quartr-doctor` (checks adb, the emulator, the app and that no login screen
shows) and `quartr-dry-run --ticker ASTS` (opens one transcript and reports what it read). Real pulls start only
after both pass. The emulator must be running and the app signed in whenever a Quartr pull runs.
If the app logs you out or shows an error or upgrade screen, the pull stops and says so.
