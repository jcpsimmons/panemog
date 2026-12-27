"""Shell completion scripts for mog / panemog."""

from __future__ import annotations

ZSH_COMPLETION = r"""#compdef mog panemog

_mog_sessions() {
  local -a sessions
  if (( $+commands[zellij] )); then
    sessions=(${(f)"$(zellij list-sessions --no-formatting 2>/dev/null | awk 'NF {print $1}')"})
  fi
  if (( ${#sessions} )); then
    _describe -t sessions 'zellij session' sessions
  else
    _message 'session name'
  fi
}

_mog_presets() {
  local -a presets
  if (( $+commands[mog] )); then
    presets=(${(f)"$(mog preset list --json 2>/dev/null | python3 -c 'import json,sys; d=json.load(sys.stdin); print("\n".join(sorted((d.get("presets") or {}).keys())))' 2>/dev/null)"})
  fi
  if (( ${#presets} )); then
    _describe -t presets 'workspace preset' presets
  else
    _message 'preset name'
  fi
}

_mog_pet_eye() {
  local curcontext="$curcontext" state line
  typeset -A opt_args

  local -a eye_actions
  eye_actions=(
    'status:Show eye-tracking status, engine, and latest track'
    'on:Enable eye tracking (alias for eyes)'
    'eyes:CyberPet eyes follow your gaze'
    'follow:CyberPet walks toward your gaze'
    'focus:Gaze-dwell focuses Zellij panes with reticle'
    'reticle:Alias for focus mode'
    'off:Turn off eye tracking'
    'toggle:Toggle eye tracking on/off'
    'cameras:List available macOS cameras'
    'tracks:List recorded eye-tracking sessions'
    'calibrate:Run fullscreen gaze calibration (smooth pursuit default)'
    'export:Export a recorded eye track (json/csv/svg/blender/ae/all)'
    'setup:Install SOTA MediaPipe/ONNX neural eye-tracker runtime'
    'engine:Inspect or switch eye gaze model'
    'voice:Voice follows gaze on/off/toggle'
  )

  _arguments -C \
    '(-h --help)'{-h,--help}'[Show help]' \
    '(-s --session)'{-s,--session}'[Zellij session name]:session:_mog_sessions' \
    '--camera[Camera name or ID]:camera:' \
    '--fps[Capture or export FPS]:fps:' \
    '--no-rec[Disable session eye-track recording]' \
    '--flip-x[Flip horizontal camera gaze axis]' \
    '--flip-y[Flip vertical camera gaze axis]' \
    '--json[Output JSON]' \
    '--config[Path to config.toml]:config file:_files' \
    '1:eye action:->eye_action' \
    '*::arg:->eye_arg'

  case "$state" in
    eye_action)
      _describe -t eye-actions 'eye action' eye_actions
      ;;
    eye_arg)
      case "${line[1]}" in
        calibrate)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help]' \
            '(-s --session)'{-s,--session}'[Zellij session name]:session:_mog_sessions' \
            '--static[Use static multi-point X calibration instead of smooth pursuit]' \
            '--tui[Run fullscreen black calibration TUI in current terminal]' \
            '--no-tui[Queue calibration without opening a Zellij calibration pane]' \
            '--if-active[Only calibrate when eye tracking is active]' \
            '--json[Output JSON]' \
            '--config[Path to config.toml]:config file:_files' \
            '1:calibration mode:((center\:"Quick 2s center-only calibration" static\:"Multi-point X grid across panes" reset\:"Clear saved calibration"))'
          ;;
        engine)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help]' \
            '(-s --session)'{-s,--session}'[Zellij session name]:session:_mog_sessions' \
            '--json[Output JSON]' \
            '--config[Path to config.toml]:config file:_files' \
            '1:engine:(auto sota vision)'
          ;;
        setup)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help]' \
            '(-s --session)'{-s,--session}'[Zellij session name]:session:_mog_sessions' \
            '--json[Output JSON]' \
            '--config[Path to config.toml]:config file:_files' \
            '1:option:(force)'
          ;;
        export)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help]' \
            '(-s --session)'{-s,--session}'[Zellij session name]:session:_mog_sessions' \
            '(--format --fmt)'{--format,--fmt}'[Export format]:format:(json csv svg blender ae all)' \
            '--out[Output directory]:directory:_files -/' \
            '--fps[Export FPS]:fps:' \
            '--width[Export canvas width]:width:' \
            '--height[Export canvas height]:height:' \
            '--json[Output JSON]' \
            '--config[Path to config.toml]:config file:_files' \
            '1:track:(latest)'
          ;;
        on|eyes|follow|focus|reticle)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help]' \
            '(-s --session)'{-s,--session}'[Zellij session name]:session:_mog_sessions' \
            '--camera[Camera name or ID]:camera:' \
            '--fps[Capture FPS]:fps:' \
            '--no-rec[Disable session eye-track recording]' \
            '--flip-x[Flip horizontal camera gaze axis]' \
            '--flip-y[Flip vertical camera gaze axis]' \
            '--json[Output JSON]' \
            '--config[Path to config.toml]:config file:_files'
          ;;
        status|off|toggle|cameras|tracks)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help]' \
            '(-s --session)'{-s,--session}'[Zellij session name]:session:_mog_sessions' \
            '--json[Output JSON]' \
            '--config[Path to config.toml]:config file:_files'
          ;;
      esac
      ;;
  esac
}

_mog_pet() {
  local curcontext="$curcontext" state line
  typeset -A opt_args

  local -a pet_actions
  pet_actions=(
    'status:Show pet daemon status and bond stats'
    'on:Enable CyberPet overlay daemon'
    'off:Disable CyberPet overlay daemon'
    'toggle:Toggle CyberPet overlay on/off'
    'once:Evaluate one CyberPet target snapshot'
    'tricks:List all 64 CyberPet animations'
    'trick:Trigger a specific or random animation'
    'feed:Toss a snack to CyberPet'
    'play:Launch an interactive physics toy'
    'say:Display a custom pixel speech bubble'
    'quip:Speak a window-aware or Atari / golden-age arcade line'
    'talk:Set intermittent speech mode (off/quiet/normal/chatty)'
    'game:Toggle Missile Command / Brick Breaker game mode (missile/breakout/toggle/off/status)'
    'pat:Pet CyberPet for a purr and heart burst'
    'skin:Switch retro palette skin or auto circadian'
    'mood:Switch CyberPet behavioral chapter'
    'name:View or rename your CyberPet companion'
    'journal:Display companion stats and collectibles'
    'eye:[experimental] Camera eye tracking and animation export'
  )

  _arguments -C \
    '(-h --help)'{-h,--help}'[Show help]' \
    '(-s --session)'{-s,--session}'[Zellij session name]:session:_mog_sessions' \
    '--json[Output JSON]' \
    '--config[Path to config.toml]:config file:_files' \
    '1:action:->pet_action' \
    '*::arg:->pet_arg'

  case "$state" in
    pet_action)
      _describe -t pet-actions 'pet action' pet_actions
      ;;
    pet_arg)
      case "${line[1]}" in
        trick)
          local -a pet_tricks
          pet_tricks=(random nap_curl groom_paw big_stretch yawn_big tail_swish ear_twitch_blink loaf_mode sip_coffee ramen_nom synth_headphones chase_laser butterfly_watch reading_manual bonsai_trim campfire_warm rain_umbrella stargaze_blanket firefly_jar telescope_sky vinyl_spin cassette_tape paper_plane origami_crane fishing_bobber laptop_hack keytar_shred dj_turntable wizard_cast skateboard_ollie jetpack_hover meditate_levitate juggle_tokens solder_pcb oscilloscope_tune rubber_duck synth_patchbay server_rack_blink whiteboard_math espresso_double floppy_save radar_sweep terminal_matrix flag_wave megaphone_shout siren_hat jump_jacks laser_eyes drum_roll knock_glass hourglass_flip spotlight_beam tap_foot pager_buzz nyan_sprint backflip_spin moonwalk_glide ufo_abduct_beam fireworks_cheer matrix_shades aurora_curtain shooting_star trophy_lift confetti_pop constellation_draw)
          _describe -t pet-tricks 'pet animation' pet_tricks
          ;;
        feed)
          _values 'snack' random coffee ramen pizza boba battery floppy sushi
          ;;
        play)
          _values 'toy' random ball laser yarn drone
          ;;
        skin)
          _values 'skin' auto synth amber gameboy matrix vapor frost solar
          ;;
        quip)
          _values 'category' window any idle working alert celebrate overdrive night petted snack boot
          ;;
        talk)
          _values 'mode' on off quiet normal chatty
          ;;
        game)
          _values 'game_mode' missile missile-auto breakout auto toggle off status
          ;;
        mood)
          _values 'chapter' observer tinkerer explorer groover cozy
          ;;
        eye)
          _mog_pet_eye
          ;;
      esac
      ;;
  esac
}

_mog() {
  local curcontext="$curcontext" state line
  typeset -A opt_args

  local -a subcommands
  subcommands=(
    'launch:Launch or attach to the Zellij grid'
    'next:Snap straight to the next pane holding up the show'
    'focus:Fuzzy-jump to any pane'
    'zoom:Fuzzy-jump to any pane and toggle fullscreen zoom'
    'inbox:Open floating triage inbox for cooked, waiting, and ready panes'
    'peek:Peek at trimmed scrollback tail of a pane'
    'digest:Show multi-pane tail digest for waiting/idle panes'
    'add:Spawn a new agent pane and auto-balance the grid'
    'wt:Spawn, list, or clean Git worktree agent panes'
    'worktree:Alias for wt'
    'find:Search every agent chat on every machine and resume one'
    'yoink:Move agent chats from loose terminal tabs into the grid'
    'clone:Clone a pane directory into a new agent pane'
    'swap:Hot-swap a mid agent in place while keeping its cwd'
    'close:Close fresh or targeted panes and rebalance'
    'rename:Lock a manual title on a pane'
    'pin:Lock a manual title on a pane'
    'unpin:Unlock a pane manual title'
    'share:Print a simulator link for your active or configured grid'
    'balance:Fix chopped pane geometry into clean equal rows'
    'refresh:Re-apply titles and color settings across open panes'
    'top:Live interactive TUI command deck to hold frame across all panes'
    'send:Send text or a command to targeted or filtered panes'
    'history:Show timestamped session activity log and sprint replay'
    'preset:Save, inspect, delete, or run workspace presets'
    'alert:Inspect or test focus-aware sound and spoken alerts'
    'sound:Toggle or test maximalist Atari 2600 SFX mode (on/off)'
    'blast:Broadcast one prompt across panes instead of babysitting tabs'
    'diff:Floating worktree diff and ship overlay'
    'relay:Pipe output and git diff from one pane into another'
    'route:Send a task to the right agent and machine using your rules'
    'context:Show per-pane context-window usage and idle heat aging'
    'template:Save, load, or manage multi-repo workspace blueprints'
    'queue:Auto-pilot follow-up prompt queue per pane'
    'redact:Toggle livestream privacy mode against glowies'
    'save:Capture a grid checkpoint snapshot'
    'restore:Rehydrate grid from a saved checkpoint snapshot'
    'harnesses:List supported AI coding harnesses and detection modes'
    'race:Pit agents in parallel worktrees, judge who ratioed who, and merge the winner'
    'diverge:Experimental 128-branch A/B Teletext 3D tree where paths fight until one mogs'
    'setup-terminal:Configure WezTerm, Ghostty, Kitty, or iTerm2 for panemog'
    'onboard:Guided redpill setup wizard and agent-assisted self-healing'
    'serve:Start localhost/Tailscale companion web cockpit'
    'context-inject:Inspect or toggle automatic zero-bloat agent context injection'
    'help:Show CLI help or compact AI cheat sheet (--agent)'
    'fun:Aura-farming extras (pet, vibe, scores, konami, cart)'
    'scores:Arcade high-score cabinet and terminal SMV leaderboard'
    'pet:Aura-farming pixel mascot dashing to cooked panes'
    'eye:[experimental] Eye gaze pane focus, voice follows gaze'
    'vibe:Ambient Synthworld synth loop daemon'
    'konami:Neon wireframe tunnel Easter egg for maximum terminal aura'
    'cart:Export shareable Atari cartridge PNG / ANSI flex card for terminal SMV'
    'clear-at:Send /clear + Enter to the Zellij pane at a cell or cursor'
    'zoom-at:Toggle fullscreen zoom on the Zellij pane at a cell or cursor'
    'clone-at:Clone the Zellij pane at a cell or cursor into a new pane'
    'mouse:Control hover-to-focus and Wispr Flow auto-Enter daemon'
    'setup-zellij:Configure ~/.config/zellij/config.kdl with panemog UX defaults and keybinds'
    'setup-wezterm:Configure ~/.wezterm.lua for right-click /clear inside Zellij panes'
    'doctor:Check whether Zellij, hooks, watcher, and config are holding frame or cooked'
    'status:Show active grid panes and task titles'
    'setup:Detect agents, set up hooks and launch the grid'
    'init:Write default ~/.config/panemog/config.toml'
    'install:Install agent hooks for agy, claude, and codex'
    'uninstall:Remove panemog hooks'
    'splash:Preview the fullscreen animated PANEMOG intro splash'
    'completion:Print shell completion script'
    'hook:Internal hook entrypoint for agy, claude, and codex'
  )

  _arguments -C \
    '(-V --version)'{-V,--version}'[Show version and exit]' \
    '(-h --help)'{-h,--help}'[Show help and exit]' \
    '(-s --session)'{-s,--session}'[Zellij session name]:session:_mog_sessions' \
    '--agents[Agent grid spec, e.g. agy:3,claude:3]:spec:' \
    '--cols[Number of columns per row]:columns:' \
    '(-C --cwd)'{-C,--cwd}'[Working directory for all panes]:directory:_files -/' \
    '*--slot-cwd[Per-slot working directory]:directory:_files -/' \
    '--preset[Launch a saved workspace preset]:preset:_mog_presets' \
    '--template[Launch a saved multi-repo template blueprint]:template:' \
    '(-N --new)'{-N,--new}'[Launch a new independent session (e.g. panemog-2) instead of attaching]' \
    '--fresh[Replace any existing session]' \
    '--dry-run[Print generated KDL layout and exit]' \
    '--tint[Enable subtle pane background tinting]' \
    '--no-tint[Keep native terminal color scheme]' \
    '--no-splash[Skip the fullscreen intro splash]' \
    '--no-agent-context[Disable automatic panemog context pointer for agents]' \
    '--config[Path to config.toml]:config file:_files' \
    '1:command:->cmd' \
    '*::arg:->args'

  case "$state" in
    cmd)
      _describe -t commands 'mog command' subcommands
      ;;
    args)
      case "${line[1]}" in
        launch)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help]' \
            '(-s --session)'{-s,--session}'[Zellij session name]:session:_mog_sessions' \
            '--agents[Agent grid spec, e.g. agy:3,claude:3]:spec:' \
            '--cols[Number of columns per row]:columns:' \
            '(-C --cwd)'{-C,--cwd}'[Working directory for all panes]:directory:_files -/' \
            '*--slot-cwd[Per-slot working directory]:directory:_files -/' \
            '--preset[Launch a saved workspace preset]:preset:_mog_presets' \
            '--template[Launch a saved multi-repo template blueprint]:template:' \
            '(-N --new)'{-N,--new}'[Launch a new independent session (e.g. panemog-2) instead of attaching]' \
            '--fresh[Replace any existing session]' \
            '--dry-run[Print generated KDL layout and exit]' \
            '--tint[Enable subtle pane background tinting]' \
            '--no-tint[Keep native terminal color scheme]' \
            '--no-splash[Skip the fullscreen intro splash]' \
            '--no-agent-context[Disable automatic panemog context pointer for agents]' \
            '--config[Path to config.toml]:config file:_files'
          ;;
        next)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help]' \
            '(-s --session)'{-s,--session}'[Zellij session name]:session:_mog_sessions' \
            '--status[Cycle only panes with this status]:status:(waiting idle working fresh)' \
            '--all[Include working and fresh panes when cycling]' \
            '--list[Print ranked candidate panes without focusing]' \
            '--json[Output JSON]' \
            '--config[Path to config.toml]:config file:_files'
          ;;
        focus)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help]' \
            '(-z --zoom)'{-z,--zoom}'[Toggle fullscreen zoom on focused pane]' \
            '--list[Print ranked matching panes without focusing]' \
            '--json[Output JSON]' \
            '(-s --session)'{-s,--session}'[Zellij session name]:session:_mog_sessions' \
            '--config[Path to config.toml]:config file:_files' \
            '*:query:'
          ;;
        zoom)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help]' \
            '--list[Print ranked matching panes without focusing]' \
            '--json[Output JSON]' \
            '(-s --session)'{-s,--session}'[Zellij session name]:session:_mog_sessions' \
            '--config[Path to config.toml]:config file:_files' \
            '*:query:'
          ;;
        inbox)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help]' \
            '(-s --session)'{-s,--session}'[Zellij session name]:session:_mog_sessions' \
            '--waiting-only[Include only waiting panes]' \
            '--once[Render one snapshot and exit]' \
            '--json[Output JSON]' \
            '--interval[Refresh interval in seconds]:seconds:' \
            '--config[Path to config.toml]:config file:_files'
          ;;
        peek)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help]' \
            '(-n --lines)'{-n,--lines}'[Number of trailing lines]:lines:' \
            '--full[Capture full scrollback instead of viewport only]' \
            '--ansi[Preserve ANSI styling]' \
            '--json[Output JSON]' \
            '--wait[Wait for key press before closing]' \
            '(-s --session)'{-s,--session}'[Zellij session name]:session:_mog_sessions' \
            '--config[Path to config.toml]:config file:_files' \
            '1:target:'
          ;;
        digest)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help]' \
            '--all[Include working, fresh, and untracked panes]' \
            '(-n --lines)'{-n,--lines}'[Trailing lines per pane]:lines:' \
            '--summarize[Include concise 1-line summary]' \
            '--json[Output JSON]' \
            '(-s --session)'{-s,--session}'[Zellij session name]:session:_mog_sessions' \
            '--config[Path to config.toml]:config file:_files'
          ;;
        add)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help]' \
            '(-s --session)'{-s,--session}'[Zellij session name]:session:_mog_sessions' \
            '(-C --cwd)'{-C,--cwd}'[Working directory for the new pane]:directory:_files -/' \
            '(-d --direction)'{-d,--direction}'[Direction to open pane]:direction:(right down)' \
            '(-f --floating)'{-f,--floating}'[Open as floating pane]' \
            '--no-balance[Skip auto-balancing after spawning]' \
            '(-w --worktree)'{-w,--worktree}'[Create/reuse Git worktree for branch]:branch:' \
            '--base[Base Git ref for new worktree branch]:ref:' \
            '--dry-run[Print planned command without spawning]' \
            '--config[Path to config.toml]:config file:_files' \
            '1:agent:(agy claude codex)'
          ;;
        wt|worktree)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help]' \
            '(-s --session)'{-s,--session}'[Zellij session name]:session:_mog_sessions' \
            '(-C --cwd)'{-C,--cwd}'[Repository working directory]:directory:_files -/' \
            '--base[Base Git ref for creating a new branch]:ref:' \
            '(-f --floating)'{-f,--floating}'[Open as floating pane]' \
            '--no-balance[Skip auto-balancing after spawning]' \
            '--dry-run[Preview without applying]' \
            '--json[Output JSON]' \
            '(-y --yes)'{-y,--yes}'[Confirm removing clean idle worktrees]' \
            '--config[Path to config.toml]:config file:_files' \
            '1:action or branch:(list clean new)' \
            '*:arg:'
          ;;
        find)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help]' \
            '(-o --open)'{-o,--open}'[Resume result N without asking]:number:' \
            '(-n --limit)'{-n,--limit}'[How many results to show]:number:' \
            '(-s --session)'{-s,--session}'[Resume in a pane of this session]:session:_mog_sessions' \
            '--refresh[Rescan every machine before searching]' \
            '--stop[Stop the background index]' \
            '--json[Print results as JSON]' \
            '--config[Path to config.toml]:config file:_files' \
            '*:word:'
          ;;
        yoink)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help]' \
            '(-s --session)'{-s,--session}'[Zellij session to move them into]:session:_mog_sessions' \
            '(-N --new)'{-N,--new}'[Start a new session holding only these chats]' \
            '--now[Interrupt chats that are mid-turn]' \
            '--min-panes[Fill the grid with fresh agents up to this many panes]:count:' \
            '--dry-run[List the chats without moving them]' \
            '--config[Path to config.toml]:config file:_files' \
            '*:match:(claude codex agy)'
          ;;
        clone)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help]' \
            '(-p --pane)'{-p,--pane}'[Source Zellij pane ID]:pane id:' \
            '(-s --session)'{-s,--session}'[Zellij session name]:session:_mog_sessions' \
            '(-f --floating)'{-f,--floating}'[Open as floating pane]' \
            '--no-balance[Skip auto-balancing after cloning]' \
            '--dry-run[Print planned command without running]' \
            '--config[Path to config.toml]:config file:_files' \
            '1:agent:(agy claude codex)'
          ;;
        swap)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help]' \
            '(-p --pane)'{-p,--pane}'[Target Zellij pane ID]:pane id:' \
            '(-s --session)'{-s,--session}'[Zellij session name]:session:_mog_sessions' \
            '--force[Swap even if pane is working or waiting]' \
            '--dry-run[Print planned command without running]' \
            '--config[Path to config.toml]:config file:_files' \
            '1:agent:(agy claude codex)'
          ;;
        close)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help]' \
            '--fresh[Sweep all fresh panes]' \
            '--current[Close focused non-plugin pane]' \
            '--force[Allow closing working or waiting panes]' \
            '(-y --yes)'{-y,--yes}'[Confirm closing multiple non-fresh panes]' \
            '--no-balance[Skip auto-balancing after closing]' \
            '--dry-run[Preview matched panes without closing]' \
            '--json[Output JSON]' \
            '(-s --session)'{-s,--session}'[Zellij session name]:session:_mog_sessions' \
            '--config[Path to config.toml]:config file:_files' \
            '1:target:'
          ;;
        rename|pin)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help]' \
            '(-u --unlock)'{-u,--unlock}'[Unlock pane title and resume auto-summarizer]' \
            '(-p --pane)'{-p,--pane}'[Target Zellij pane ID]:pane id:' \
            '(-s --session)'{-s,--session}'[Zellij session name]:session:_mog_sessions' \
            '--config[Path to config.toml]:config file:_files' \
            '*:title:'
          ;;
        unpin)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help]' \
            '(-p --pane)'{-p,--pane}'[Target Zellij pane ID]:pane id:' \
            '(-s --session)'{-s,--session}'[Zellij session name]:session:_mog_sessions' \
            '--config[Path to config.toml]:config file:_files'
          ;;
        share)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help]' \
            '--agents[Agent grid spec]:agents:' \
            '--cols[Reflow the preview]:columns:(1 2 3 4 5 6)' \
            '--config[Path to config.toml]:config file:_files'
          ;;
        balance)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help]' \
            '(-s --session)'{-s,--session}'[Zellij session name]:session:_mog_sessions' \
            '--rows[Force number of balanced rows]:rows:' \
            '--cols[Max columns per row]:columns:' \
            '--dry-run[Print generated KDL layout without applying]' \
            '--config[Path to config.toml]:config file:_files'
          ;;
        refresh)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help]' \
            '(-s --session)'{-s,--session}'[Zellij session name]:session:_mog_sessions' \
            '--tint[Enable subtle pane background tinting]' \
            '--no-tint[Keep native terminal color scheme]' \
            '--no-splash[Skip the fullscreen intro splash]' \
            '--no-agent-context[Disable automatic panemog context pointer for agents]' \
            '--config[Path to config.toml]:config file:_files'
          ;;
        top)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help]' \
            '(-s --session)'{-s,--session}'[Zellij session name]:session:_mog_sessions' \
            '--interval[Refresh interval in seconds]:seconds:' \
            '--once[Render one snapshot and exit]' \
            '--keep-open[Stay open after focusing a pane]' \
            '--config[Path to config.toml]:config file:_files'
          ;;
        send)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help]' \
            '(-s --session)'{-s,--session}'[Zellij session name]:session:_mog_sessions' \
            '(-m --message --text)'{-m,--message,--text}'[Text or command to send]:text:' \
            '--status[Filter target panes by status]:status:(working idle waiting fresh)' \
            '--idle[Target idle panes]' \
            '--agent[Filter target panes by agent]:agent:(agy claude codex)' \
            '--all[Target all panes]' \
            '(-y --yes)'{-y,--yes}'[Confirm sending to all panes]' \
            '--no-enter[Write text without pressing Enter]' \
            '--exclude-self[Skip the current pane]' \
            '--dry-run[Preview matched panes without sending]' \
            '--json[Output JSON]' \
            '--config[Path to config.toml]:config file:_files' \
            '*:target or text:'
          ;;
        preset)
          local -a preset_actions
          preset_actions=(
            'save:Save active tab layout as a preset'
            'list:List saved workspace presets'
            'show:Show a saved workspace preset'
            'delete:Delete a saved workspace preset'
            'run:Launch a saved workspace preset'
          )
          _arguments -C \
            '(-h --help)'{-h,--help}'[Show help]' \
            '1:action:->preset_action' \
            '*::arg:->preset_args'
          case "$state" in
            preset_action)
              _describe -t preset-actions 'preset action' preset_actions
              ;;
            preset_args)
              case "${line[1]}" in
                save)
                  _arguments \
                    '(-s --session)'{-s,--session}'[Zellij session name]:session:_mog_sessions' \
                    '--dry-run[Print preset TOML without writing]' \
                    '--config[Path to config.toml]:config file:_files' \
                    '1:preset name:_mog_presets'
                  ;;
                show|delete)
                  _arguments \
                    '--json[Output JSON]' \
                    '--config[Path to config.toml]:config file:_files' \
                    '1:preset name:_mog_presets'
                  ;;
                run)
                  _arguments \
                    '(-s --session)'{-s,--session}'[Zellij session name]:session:_mog_sessions' \
                    '--fresh[Replace any existing session]' \
                    '--dry-run[Print generated KDL layout and exit]' \
                    '--config[Path to config.toml]:config file:_files' \
                    '1:preset name:_mog_presets'
                  ;;
                list)
                  _arguments \
                    '--json[Output JSON]' \
                    '--config[Path to config.toml]:config file:_files'
                  ;;
              esac
              ;;
          esac
          ;;
        sound)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help]' \
            '--slot[Slot number (1-6) for hover cue]:slot:(1 2 3 4 5 6)' \
            '--agent[Agent name for done cue]:agent:(agy claude codex)' \
            '--combo[Ack combo tier (1-4)]:combo:(1 2 3 4)' \
            '--volume[Playback volume multiplier]:volume:' \
            '--json[Output JSON]' \
            '--config[Path to config.toml]:config file:_files' \
            '1:action:(on off toggle status test)' \
            '2:cue:(boot done waiting working clear wispr hover ack pane_add pane_close balance popup_open popup_close overdrive_6up)'
          ;;
        route)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help]' \
            '--to[Use this agent or agent@machine]:target:' \
            '(-y --yes)'{-y,--yes}'[Send without asking]' \
            '--dry-run[Show the pick without sending]' \
            '--check[Test the rules, the model and every machine]' \
            '--example[Print an example router.toml]' \
            '(-C --cwd)'{-C,--cwd}'[Folder the task is about]:folder:_files -/' \
            '--json[Output JSON]' \
            '(-s --session)'{-s,--session}'[Zellij session name]:session:_mog_sessions' \
            '--config[Path to config.toml]:config file:_files' \
            '*:task:'
          ;;
        blast)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help]' \
            '(-p --prompt)'{-p,--prompt}'[Prompt text to broadcast]:prompt:' \
            '--all[Broadcast to all agent panes]' \
            '--idle[Broadcast to idle panes]' \
            '--fresh[Broadcast to fresh panes]' \
            '--agent[Filter by agent]:agent:(agy claude codex opencode cursor grok)' \
            '--panes[Comma-separated target pane IDs]:panes:' \
            '--exclude[Comma-separated pane IDs to exclude]:panes:' \
            '--no-enter[Send text without pressing Enter]' \
            '--stagger-ms[Stagger delay between sends in ms]:ms:' \
            '--dry-run[Preview targets without sending]' \
            '--json[Output JSON]' \
            '(-s --session)'{-s,--session}'[Zellij session name]:session:_mog_sessions' \
            '--config[Path to config.toml]:config file:_files'
          ;;
        diff)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help]' \
            '--dirty-only[Show only paned worktrees with uncommitted changes]' \
            '--plain[Plain output without ANSI formatting]' \
            '--once[Print snapshot once and exit]' \
            '--interval[Watch refresh interval in seconds]:seconds:' \
            '(-p --pane)'{-p,--pane}'[Target pane ID]:pane:' \
            '--json[Output JSON]' \
            '(-s --session)'{-s,--session}'[Zellij session name]:session:_mog_sessions' \
            '--config[Path to config.toml]:config file:_files'
          ;;
        relay)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help]' \
            '--from-focused[Use currently focused pane as source]' \
            '(-n --lines)'{-n,--lines}'[Scrollback tail lines to forward]:lines:' \
            '--diff[Include git diff summary from source pane]' \
            '(-p --prompt)'{-p,--prompt}'[Prompt prefix for target pane]:prompt:' \
            '--max-chars[Maximum payload characters]:chars:' \
            '--no-enter[Paste without pressing Enter]' \
            '--force[Send even if target pane is working]' \
            '--dry-run[Preview relay payload without sending]' \
            '--json[Output JSON]' \
            '(-s --session)'{-s,--session}'[Zellij session name]:session:_mog_sessions' \
            '--config[Path to config.toml]:config file:_files' \
            '1:source pane:' \
            '2:target pane:'
          ;;
        context)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help]' \
            '(-p --pane)'{-p,--pane}'[Inspect a specific pane ID]:pane:' \
            '--agent[Filter by agent]:agent:(agy claude codex opencode cursor grok)' \
            '--json[Output JSON]' \
            '(-s --session)'{-s,--session}'[Zellij session name]:session:_mog_sessions' \
            '--config[Path to config.toml]:config file:_files'
          ;;
        template)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help]' \
            '--json[Output JSON]' \
            '(-s --session)'{-s,--session}'[Zellij session name]:session:_mog_sessions' \
            '1:action:(save load run list show delete)' \
            '2:name:'
          ;;
        queue)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help]' \
            '--json[Output JSON]' \
            '(-s --session)'{-s,--session}'[Zellij session name]:session:_mog_sessions' \
            '1:action:(add list clear pause resume next)'
          ;;
        redact)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help]' \
            '--global[Apply across all sessions]' \
            '(-s --session)'{-s,--session}'[Zellij session name]:session:_mog_sessions' \
            '--json[Output JSON]' \
            '--config[Path to config.toml]:config file:_files' \
            '1:action:(on off toggle status)'
          ;;
        save)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help]' \
            '--list[List saved grid checkpoints]' \
            '--dry-run[Preview checkpoint without writing]' \
            '(-s --session)'{-s,--session}'[Zellij session name]:session:_mog_sessions' \
            '--json[Output JSON]' \
            '--config[Path to config.toml]:config file:_files'
          ;;
        restore)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help]' \
            '--list[List available checkpoints]' \
            '--resume[Auto-resume saved agent sessions]' \
            '--no-resume[Launch fresh agent shells without resuming]' \
            '--fresh[Replace any running session]' \
            '--dry-run[Preview checkpoint restore]' \
            '(-s --session)'{-s,--session}'[Zellij session name]:session:_mog_sessions' \
            '--json[Output JSON]' \
            '--config[Path to config.toml]:config file:_files' \
            '1:snapshot:'
          ;;
        zoom-at)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help]' \
            '--col[0-based column coordinate]:col:' \
            '--row[0-based row coordinate]:row:' \
            '--from-cursor[Resolve cursor cell from macOS pointer + window bounds]' \
            '--cols[Terminal pane columns]:cols:' \
            '--rows[Terminal pane rows]:rows:' \
            '--pane-px[Pane pixel dimensions WxH]:dims:' \
            '--win-px[Window pixel dimensions WxH]:dims:' \
            '--dpi[Window DPI]:dpi:' \
            '--tab-bar[Whether tab bar is visible (0 or 1)]:flag:(0 1)' \
            '--tab-bar-bottom[Whether tab bar is at bottom (0 or 1)]:flag:(0 1)' \
            '--title[Pane title hint]:title:' \
            '--pid[Terminal PID]:pid:' \
            '(-s --session)'{-s,--session}'[Zellij session name]:session:_mog_sessions' \
            '--dry-run[Preview without toggling zoom]' \
            '--json[Output JSON]' \
            '--config[Path to config.toml]:config file:_files'
          ;;
        clone-at)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help]' \
            '--col[0-based column coordinate]:col:' \
            '--row[0-based row coordinate]:row:' \
            '--from-cursor[Resolve cursor cell from macOS pointer + window bounds]' \
            '--cols[Terminal pane columns]:cols:' \
            '--rows[Terminal pane rows]:rows:' \
            '--pane-px[Pane pixel dimensions WxH]:dims:' \
            '--win-px[Window pixel dimensions WxH]:dims:' \
            '--dpi[Window DPI]:dpi:' \
            '--tab-bar[Whether tab bar is visible (0 or 1)]:flag:(0 1)' \
            '--tab-bar-bottom[Whether tab bar is at bottom (0 or 1)]:flag:(0 1)' \
            '--title[Pane title hint]:title:' \
            '--pid[Terminal PID]:pid:' \
            '--agent[Agent CLI to launch in clone]:agent:(agy claude codex opencode cursor grok)' \
            '(-f --floating)'{-f,--floating}'[Spawn cloned pane as floating window]' \
            '--no-balance[Skip rebalancing after cloning]' \
            '(-s --session)'{-s,--session}'[Zellij session name]:session:_mog_sessions' \
            '--dry-run[Preview without cloning]' \
            '--json[Output JSON]' \
            '--config[Path to config.toml]:config file:_files'
          ;;
        hook)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help]' \
            '--config[Path to config.toml]:config file:_files' \
            '1:agent:(agy claude codex)' \
            '2:event:'
          ;;
        doctor)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help]' \
            '(-s --session)'{-s,--session}'[Zellij session name]:session:_mog_sessions' \
            '--fix[Start missing watcher and prune orphaned states]' \
            '--json[Output JSON report]' \
            '--config[Path to config.toml]:config file:_files'
          ;;
        history)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help]' \
            '--today[Show activity since local midnight with summary]' \
            '--since[Time spec e.g. today, yesterday, 2h, 7d]:since:' \
            '(-s --session)'{-s,--session}'[Filter by Zellij session name]:session:_mog_sessions' \
            '(-p --pane)'{-p,--pane}'[Filter by pane ID]:pane id:' \
            '--agent[Filter by agent name]:agent:(agy claude codex)' \
            '--summary[Include sprint summary footer]' \
            '--limit[Maximum events to show]:limit:' \
            '--json[Output JSON report]' \
            '--config[Path to config.toml]:config file:_files'
          ;;
        alert)
          local -a alert_actions
          alert_actions=(
            'status:Show alert settings, DND state, and cooldown'
            'test:Trigger a test sound or spoken alert'
          )
          _arguments -C \
            '(-h --help)'{-h,--help}'[Show help]' \
            '1:action:->alert_action' \
            '*::arg:->alert_args'
          case "$state" in
            alert_action)
              _describe -t alert-actions 'alert action' alert_actions
              ;;
            alert_args)
              case "${line[1]}" in
                status)
                  _arguments \
                    '--json[Output JSON]' \
                    '--config[Path to config.toml]:config file:_files'
                  ;;
                test)
                  _arguments \
                    '--mode[Alert mode]:mode:(waiting done)' \
                    '--sound[Test sound alert]' \
                    '--speak[Test spoken alert]' \
                    '--config[Path to config.toml]:config file:_files'
                  ;;
              esac
              ;;
          esac
          ;;
        clear-at)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help]' \
            '--col[0-based column coordinate]:col:' \
            '--row[0-based row coordinate]:row:' \
            '--from-cursor[Resolve cursor cell from macOS pointer + window bounds]' \
            '--cols[WezTerm pane columns]:cols:' \
            '--rows[WezTerm pane rows]:rows:' \
            '--pane-px[WezTerm pane pixel dimensions WxH]:dims:' \
            '--win-px[WezTerm window pixel dimensions WxH]:dims:' \
            '--dpi[Window DPI]:dpi:' \
            '--tab-bar[Whether tab bar is visible (0 or 1)]:flag:(0 1)' \
            '--tab-bar-bottom[Whether tab bar is at bottom (0 or 1)]:flag:(0 1)' \
            '--title[Pane title hint for session lookup]:title:' \
            '(-s --session)'{-s,--session}'[Zellij session name]:session:_mog_sessions' \
            '--command[Command to send]:command:' \
            '--any[Allow sending to non-agent panes]' \
            '--no-clear-line[Do not send Ctrl+U before command]' \
            '--dry-run[Preview target pane without sending keys]' \
            '--json[Output JSON]' \
            '--config[Path to config.toml]:config file:_files'
          ;;
        mouse)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help]' \
            '(-s --session)'{-s,--session}'[Zellij session name]:session:_mog_sessions' \
            '--json[Output JSON status]' \
            '--config[Path to config.toml]:config file:_files' \
            '1:action:(status start stop on off hover-on hover-off wispr-on wispr-off)'
          ;;
        setup-zellij)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help]' \
            '--config-file[Path to Zellij config.kdl]:kdl file:_files' \
            '--no-keys[Skip installing Alt+Shift keybindings]' \
            '--keep-hover[Keep default mouse_hover_effects]' \
            '--dry-run[Print planned block without modifying config.kdl]' \
            '--uninstall[Remove panemog block from Zellij config.kdl]'
          ;;
        setup-wezterm)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help]' \
            '--path[Path to .wezterm.lua]:lua file:_files' \
            '--dry-run[Print planned change without writing]' \
            '--remove[Remove panemog right-click block from .wezterm.lua]' \
            '--print[Print generated Lua snippet]' \
            '--config[Path to config.toml]:config file:_files'
          ;;
        status)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help]' \
            '(-s --session)'{-s,--session}'[Zellij session name]:session:_mog_sessions' \
            '--json[Output JSON]' \
            '(-w --watch)'{-w,--watch}'[Watch panes in live TUI dashboard]' \
            '--interval[Watch refresh interval in seconds]:seconds:' \
            '--once[Render one snapshot and exit]' \
            '--keep-open[Stay open after focusing a pane]' \
            '--config[Path to config.toml]:config file:_files'
          ;;
        setup)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help]' \
            '--agents[Agent grid spec]:agents:' \
            '--cols[Columns for --agents]:columns:' \
            '--config[Path to config.toml]:config file:_files' \
            '--dry-run[Preview setup without writing or launching]'
          ;;
        init)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help]' \
            '--force[Overwrite existing config.toml]' \
            '--config[Target config path]:config file:_files'
          ;;
        install|uninstall)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help]' \
            '--only[Limit to one agent]:agent:(agy claude codex)'
          ;;
        splash)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help]' \
            '--duration[Animation duration in seconds]:seconds:' \
            '--static[Print final frame once and exit]' \
            '--no-color[Disable ANSI color escapes]' \
            '--config[Path to config.toml]:config file:_files'
          ;;
        harnesses)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help]' \
            '--json[Output JSON]' \
            '--config[Path to config.toml]:config file:_files'
          ;;
        race)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help]' \
            '--agents[Comma-separated contestants]:agents:' \
            '--test[Validation test command]:command:' \
            '(-C --cwd)'{-C,--cwd}'[Repository working directory]:directory:_files -/' \
            '--base[Base git ref]:ref:' \
            '--dry-run[Preview without creating worktrees]' \
            '--json[Output JSON]' \
            '(-s --session)'{-s,--session}'[Zellij session name]:session:_mog_sessions' \
            '1:action or prompt:(status judge pick clean)'
          ;;
        setup-terminal)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help]' \
            '--terminal[Terminal emulator]:terminal:(auto wezterm ghostty kitty iterm2)' \
            '--config[Path to terminal config]:file:_files' \
            '--path[Explicit config file path]:file:_files' \
            '--dry-run[Preview without writing]' \
            '--check[Check terminal configuration]' \
            '--json[Output JSON]'
          ;;
        onboard)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help]' \
            '(-y --yes)'{-y,--yes}'[Accept recommended defaults]' \
            '--heal[Pipe doctor failures into installed agent to self-heal]' \
            '--agent[Preferred agent for self-heal]:agent:(claude agy codex grok opencode cursor)' \
            '--dry-run[Preview without making changes]' \
            '--json[Output JSON]' \
            '(-s --session)'{-s,--session}'[Zellij session name]:session:_mog_sessions'
          ;;
        serve)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help]' \
            '--host[Bind host (default 127.0.0.1)]:host:' \
            '--port[Bind port (default 8765)]:port:' \
            '--tailscale[Bind Tailscale IPv4 interface]' \
            '--token[Explicit bearer token]:token:' \
            '--no-auth[Disable bearer token requirement]' \
            '--interval[SSE refresh interval]:seconds:' \
            '--dry-run[Print cockpit URL without listening]' \
            '--json[Output JSON]' \
            '(-s --session)'{-s,--session}'[Zellij session name]:session:_mog_sessions'
          ;;
        context-inject)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help]' \
            '--skill[Install managed SKILL.md]' \
            '--uninstall-skill[Remove managed SKILL.md]' \
            '--force[Overwrite unmanaged skill file]' \
            '--json[Output JSON]' \
            '1:action:(status on off)'
          ;;
        help)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help]' \
            '--agent[Print compact cheat sheet for AI agents]' \
            '--json[Output JSON]'
          ;;
        scores)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help]' \
            '--initials[Set 3-char initials]:initials:' \
            '--today[Highlight today'\''s score]' \
            '--no-sync[Skip automatic local agent token log sync]' \
            '--days[Token log lookback window in days]:days:' \
            '--reset[Clear high scores]' \
            '(-y --yes)'{-y,--yes}'[Confirm reset]' \
            '--no-rivals[Hide 1983 Atari CPU rivals]' \
            '--no-color[Disable ANSI neon CRT colors]' \
            '--json[Output JSON]' \
            '--config[Path to config.toml]:config file:_files' \
            '1:action:(show sync reset)'
          ;;
        pet)
          _mog_pet
          ;;
        eye)
          _mog_pet_eye
          ;;
        vibe)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help]' \
            '(-s --session)'{-s,--session}'[Zellij session name]:session:_mog_sessions' \
            '--json[Output JSON]' \
            '--config[Path to config.toml]:config file:_files' \
            '1:action:(status on off toggle chill hyper)'
          ;;
        konami)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help]' \
            '--duration[Tunnel duration in seconds]:seconds:' \
            '--static[Print single frame and exit]' \
            '--no-color[Disable ANSI colors]'
          ;;
        fun)
          _arguments '1:toy:(pet vibe scores konami cart)' '*::arg:_default'
          ;;
        cart)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help]' \
            '(-o --output)'{-o,--output}'[Output PNG path]:file:_files' \
            '--ansi[Render ANSI cartridge card to terminal]' \
            '--open[Open PNG after saving]' \
            '--json[Output JSON]' \
            '(-s --session)'{-s,--session}'[Zellij session name]:session:_mog_sessions'
          ;;
        completion)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help]' \
            '1:shell:(zsh)'
          ;;
        diverge)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help]' \
            '1:action:(start 3d zoom zoom-out split prune crown pause stop steer merge graph status list clean audit)' \
            '*::arg:_default'
          ;;
      esac
      ;;
  esac
}

if [ "$funcstack[1]" = "_mog" ]; then
  _mog "$@"
else
  compdef _mog mog panemog
fi
"""


def render_completion(shell: str) -> str:
    """Return shell completion script text for the requested shell."""
    if shell == "zsh":
        return ZSH_COMPLETION
    raise ValueError(f"Unsupported shell: {shell!r} (supported: zsh)")
