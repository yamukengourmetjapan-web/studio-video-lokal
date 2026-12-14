# Studio Video Lokal

Studio Video Lokal is a local Windows application for assembling short videos with WanGP, Indonesian Windows speech, subtitles, and FFmpeg. You can write a prompt for each scene, preview it, and export the result. The web interface runs on the loopback address. Projects and generated media stay on your machine.

## Run version 0.3.0

1. Install Python 3, FFmpeg and FFprobe. For AI clips, prepare a working local WanGP installation. For narration, install an Indonesian Windows voice.
2. Copy `config.example.json` to `config.json` and set the paths to your local tools. The example configuration lists the available options.
3. On Windows, run `MULAI_STUDIO.bat` and open the local address printed by the launcher.

The Indonesian guide covers creating a project, previewing clips, narration, subtitles and rendering. [Panduan penggunaan](MULAI_DI_SINI.md)

## Tests

From the repository root, run `python -m unittest discover -v`. The integration tests use temporary project directories. Tests that render media require FFmpeg and FFprobe.

## License

The original application code and procedural test assets are licensed under MIT. External models and programs carry their own licenses. [License](LICENSE)
