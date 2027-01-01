# AirShare

Trasferimento di file, foto, video e testi tra dispositivi sulla stessa rete, senza server.
Versione 0.3 per **Windows**, **macOS** e **Android**.

I file pronti da installare sono nella pagina **Releases**.

## Installazione
- **Windows:** avvia `AirShare.exe`.
- **Android:** installa `AirShare.apk`.
- **Mac:** apri il DMG (AppleSilicon o Intel) e trascina AirShare in Applicazioni.
  L'app non è firmata da Apple: al primo avvio vai in Impostazioni di Sistema >
  Privacy e sicurezza > "Apri comunque", e consenti l'accesso alla rete locale.

PC e telefono devono essere sulla stessa rete. Di default i file vengono accettati senza chiedere:
su reti pubbliche attiva "Chiedi prima di accettare" nelle Impostazioni.

## Compilare
- Windows: `pip install flet pystray` e poi `python crea_exe.py`
- Android: `cd android` e poi `./gradlew assembleDebug` (JDK 17, Android SDK 35)
- Mac: `bash mac/build.sh` su un Mac, oppure il workflow "DMG per Mac" nella scheda Actions

Ideato e creato da Patrizio Angelini, sviluppato con l'aiuto di Claude (Anthropic).
