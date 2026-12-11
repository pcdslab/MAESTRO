# Installing Proteomics Assistant SaeedLab (macOS)

[![Download for macOS](https://img.shields.io/badge/Download_for_macOS-0078D4?style=for-the-badge&logo=apple&logoColor=white)](https://github.com/KarimSmash-Charka/MAESTRO/releases/download/v0.1.0-llm/ProteomicsAssistant.zip)

## Requirements
- A Mac with Apple Silicon (M1 or newer). Intel Macs are not supported.
- macOS 14 Sonoma or newer.
- Memory: 16 GB minimum, 24 GB or more recommended. The local language model (qwen3:14b) needs about 11–13 GB on its own.
- Free disk space: at least 20 GB. The model is about 9.3 GB.
- Internet on the first launch. The app downloads Ollama (if you don't have it), the language model and Crux.
- Rosetta 2, needed for the FDR step (Crux). If it's missing, install it in Terminal:
  ```bash
  softwareupdate --install-rosetta --agree-to-license
  ```

## Install
1. Unzip the archive and drag `ProteomicsAssistant.app` into **Applications**. Do this before you open it. If you open it straight from Downloads, macOS runs it from a temporary read-only copy.
2. Open it from Applications. The app is not signed with an Apple Developer ID, so macOS blocks the first launch:
   - **macOS 15 and newer:** double-click the app and click **Done** in the warning. Then open **System Settings → Privacy & Security**, scroll down, and click **Open Anyway** next to the "ProteomicsAssistant was blocked" line. Enter your password. The button stays visible for about an hour after the blocked attempt.
   - **macOS 14:** right-click the app, choose **Open**, then **Open** again.
3. If macOS says the app **"is damaged and can't be opened"**, there is no Open Anyway button. Run this once in Terminal, then open the app normally:
   ```bash
   xattr -dr com.apple.quarantine /Applications/ProteomicsAssistant.app
   ```

You only need to do this once. After that the app opens with a normal double-click.

## First launch
The setup window downloads what's missing (Ollama, the ~9.3 GB model, Crux). This can take a while on a slow connection. Keep the window open until it finishes.

## Good to know
- macOS may ask for access to Desktop, Documents or Downloads when you pick a project folder. Allow it. Every new build of the app counts as a new app, so the question comes back after an update.
- If your network uses a proxy or inspects HTTPS traffic (some university networks do), the downloads may fail. Try another network for the first launch.
- Your runs and settings are in `~/Library/Application Support/ProteomicsAssistant`. The **Delete the App** button on the start window removes the app and that data. Results you saved to your project folder are kept.
