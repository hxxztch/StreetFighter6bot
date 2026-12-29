// Windows-only first-party account window. No browser debugging port, host objects or cookie export.
using System;
using System.Drawing;
using System.IO;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

internal sealed class BucklerView : Form
{
    const string Origin = "https://www.streetfighter.com";
    const string Root = Origin + "/6/buckler/zh-hans";
    const int MaxBytes = 12 * 1024 * 1024;
    static readonly Regex Profile = new Regex(@"\Ahttps://www\.streetfighter\.com/6/buckler/(?:[a-z]{2}(?:-[a-z]{2,4})?/)?profile/([0-9]{10})/?(?:\?[^#]*)?(?:#.*)?\z");
    static readonly Regex Command = new Regex(@"\A(?:profile [0-9]{10}|season [0-9]{10} [0-9]{1,8}|matches [0-9]{10} [1-3])\z");
    readonly WebView2 view = new WebView2();
    readonly Label notice = new Label();
    readonly Button enable = new Button();
    readonly Stream input = Console.OpenStandardInput();
    readonly Stream output = Console.OpenStandardOutput();
    readonly string folder;
    readonly bool login;
    string target;
    string selected;
    bool confirming;
    string blockedHost;
    TaskCompletionSource<int> pending;
    ulong navigation;

    [STAThread]
    static void Main(string[] args)
    {
        if (args.Length != 2 || !Path.IsPathRooted(args[1]) ||
            !Regex.IsMatch(args[0], @"\A(?:login|verify|serve)\z")) return;
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        Application.Run(new BucklerView(args[0], args[1]));
    }

    BucklerView(string mode, string path)
    {
        folder = path;
        login = mode == "login";
        Text = login ? "街霸 6 · 官网战绩授权" : "街霸 6 · 实时战绩";
        StartPosition = FormStartPosition.CenterScreen;
        Width = 1160;
        Height = 820;
        MinimumSize = new Size(840, 560);
        Font = new Font("Microsoft YaHei UI", 10);
        var top = new Panel { Height = 62, Dock = DockStyle.Top, BackColor = Color.FromArgb(19, 35, 67) };
        notice.Dock = DockStyle.Fill;
        notice.Padding = new Padding(15, 0, 8, 0);
        notice.TextAlign = ContentAlignment.MiddleLeft;
        notice.ForeColor = Color.White;
        notice.Text = "正在打开街霸 6 专用窗口…";
        enable.Dock = DockStyle.Right;
        enable.Text = "验证资料并启用";
        enable.Width = 178;
        enable.FlatStyle = FlatStyle.Flat;
        enable.FlatAppearance.BorderSize = 0;
        enable.BackColor = Color.FromArgb(255, 179, 67);
        enable.Enabled = false;
        enable.Visible = login;
        enable.Click += Confirm;
        top.Controls.Add(notice);
        top.Controls.Add(enable);
        view.Dock = DockStyle.Fill;
        Controls.Add(view);
        Controls.Add(top);
        if (!login) WindowState = FormWindowState.Minimized;
        if (mode == "verify") { ShowInTaskbar = false; Opacity = 0; }
        Shown += Start;
        FormClosing += delegate {
            if (pending != null) pending.TrySetResult(503);
        };
    }

    async void Start(object sender, EventArgs args)
    {
        try {
            var environment = await CoreWebView2Environment.CreateAsync(null, folder);
            await view.EnsureCoreWebView2Async(environment);
            var core = view.CoreWebView2;
            core.Settings.AreHostObjectsAllowed = false;
            core.Settings.IsWebMessageEnabled = false;
            core.Settings.IsPasswordAutosaveEnabled = false;
            core.Settings.IsGeneralAutofillEnabled = false;
            core.Settings.AreDevToolsEnabled = false;
            core.Settings.AreDefaultContextMenusEnabled = login;
            core.PermissionRequested += (s, e) => e.State = CoreWebView2PermissionState.Deny;
            core.DownloadStarting += (s, e) => e.Cancel = true;
            core.NewWindowRequested += (s, e) => {
                e.Handled = true;
                if (!login || !e.IsUserInitiated) return;
                Uri popup;
                if (Uri.TryCreate(e.Uri, UriKind.Absolute, out popup) && LoginHost(popup)) {
                    BeginInvoke(new Action(() => core.Navigate(popup.AbsoluteUri)));
                } else {
                    Block(popup);
                }
            };
            core.ProcessFailed += (s, e) => { if (!IsDisposed) Close(); };
            core.NavigationStarting += OnStart;
            core.NavigationCompleted += OnComplete;
            core.SourceChanged += (s, e) => ShowLocation();
            if (login) {
                core.Navigate(Origin + "/6/buckler");
                await WaitForConfirmation();
                if (!IsDisposed) Close();
                return;
            }
            var reader = new StreamReader(input, new UTF8Encoding(false), false);
            while (!IsDisposed) {
                string command = await reader.ReadLineAsync();
                if (command == null || command == "end") break;
                if (!Command.IsMatch(command)) { Send(400, ""); break; }
                await LoadPage(command);
            }
        } catch {
            if (login && !IsDisposed) {
                MessageBox.Show(this, "专用窗口未能初始化，请检查 Microsoft Edge WebView2 运行时。", "街霸 6");
            }
        }
        if (!IsDisposed) Close();
    }

    void ShowLocation()
    {
        if (IsDisposed || view.CoreWebView2 == null) return;
        var current = view.CoreWebView2.Source;
        Uri uri;
        if (!Uri.TryCreate(current, UriKind.Absolute, out uri)) return;
        if (login) {
            enable.Enabled = !confirming && Profile.IsMatch(current);
            notice.Text = uri.Host + "   ·   登录 Capcom ID 后打开「资料」，看到战绩后点击右侧按钮。";
        } else {
            notice.Text = "街霸 6   /   正在从官网读取本次查询的资料。保持窗口最小化即可。";
        }
    }

    static bool LoginHost(Uri uri)
    {
        if (uri.Scheme != "https" || !uri.IsDefaultPort || uri.UserInfo.Length != 0) return false;
        return uri.Host == "www.streetfighter.com" || uri.Host == "capcom.com" ||
            uri.Host.EndsWith(".capcom.com", StringComparison.OrdinalIgnoreCase);
    }

    void Block(Uri uri)
    {
        blockedHost = uri == null ? "未知站点" : uri.DnsSafeHost;
        notice.Text = "未打开外部登录站点 " + blockedHost + "。登录方式未切换。";
        enable.Enabled = false;
    }

    void OnStart(object sender, CoreWebView2NavigationStartingEventArgs e)
    {
        Uri uri;
        if (!Uri.TryCreate(e.Uri, UriKind.Absolute, out uri) || uri.Scheme != "https" ||
            !uri.IsDefaultPort || uri.UserInfo.Length != 0) { e.Cancel = true; return; }
        if (login) {
            blockedHost = null;
            if (!LoginHost(uri)) { Block(uri); e.Cancel = true; }
            return;
        }
        if (pending == null || e.Uri != target || e.IsRedirected) {
            e.Cancel = true;
            if (pending != null) pending.TrySetResult(uri.AbsolutePath.Contains("/auth/") ? 401 : 302);
        } else {
            navigation = e.NavigationId;
        }
    }

    void OnComplete(object sender, CoreWebView2NavigationCompletedEventArgs e)
    {
        if (login) {
            if (blockedHost != null) return;
            ShowLocation();
            if (!e.IsSuccess || e.HttpStatusCode >= 400) {
                enable.Enabled = false;
                notice.Text = "官网未能打开此页，未更新登录。状态 " + e.HttpStatusCode + " / " + e.WebErrorStatus;
            }
        } else if (pending != null && e.NavigationId == navigation) {
            pending.TrySetResult(e.HttpStatusCode >= 400 || e.IsSuccess ? e.HttpStatusCode : 503);
        }
    }

    // Read only the fields used by the renderer. No scripts or input from QQ are evaluated.
    const string Projection = @"(() => {
        const source = document.getElementById('__NEXT_DATA__');
        if (!source) return null;
        const d = JSON.parse(source.textContent);
        const p = d.props?.pageProps;
        if (['/profile/auth','/auth/login','/auth/loginep'].includes(d.page)) return 401;
        if ([401,403,429].includes(p?.common?.statusCode)) return p.common.statusCode;
        if (p?.common?.loginUser === null || p?.common?.loginUser === false) return 401;
        if (!p || p.common?.isError || (p.common?.statusCode != null && p.common.statusCode !== 200)) return null;
        const banner = p.fighter_banner_info;
        const personal = banner?.personal_info;
        const ids = [p.sid, d.query?.sid, personal?.short_id].filter(x => x != null).map(String);
        if (!ids.length || !ids.every(x => x === ids[0])) return null;
        const info = {sid:ids[0]};
        const rows = v => Array.isArray(v) ? v.filter(x => x && typeof x === 'object') : [];
        const pick = (obj, keys) => Object.fromEntries(keys
            .filter(key => obj && ['number','string','boolean'].includes(typeof obj[key]))
            .map(key => [key, obj[key]]));
        const rank = x => pick(x, ['league_point','master_rating']);
        const character = x => pick(x, ['character_id','character_name']);
        if (p.play && Object.keys(p.play).length && personal?.fighter_id) {
            info.fighter_banner_info = {
                personal_info: {...pick(personal, ['fighter_id','platform_name']),
                    short_id:personal.short_id == null ? undefined : String(personal.short_id)},
                favorite_character_name:banner.favorite_character_name,
                favorite_character_league_info:banner.favorite_character_league_info
                    ? rank(banner.favorite_character_league_info) : null
            };
            const t = p.play;
            info.play = {
                current_season_id:t.current_season_id,
                season_ids:Array.isArray(t.season_ids) ? t.season_ids.filter(Number.isInteger) : [],
                base_info:{content_play_time_list:rows(t.base_info?.content_play_time_list)
                    .map(x => pick(x, ['content_type','play_time']))},
                character_league_infos:rows(t.character_league_infos)
                    .map(x => ({...character(x), is_played:x.is_played, league_info:rank(x.league_info)})),
                character_win_rates:rows(t.character_win_rates)
                    .map(x => ({...character(x), ...pick(x,['battle_count','win_count'])})),
                character_win_rates_by_rival_character:rows(t.character_win_rates_by_rival_character)
                    .map(x => ({...character(x), rival_character_win_rates:rows(x.rival_character_win_rates)
                        .map(y => pick(y, ['rival_character_id','rival_character_name','battle_count','win_count']))})),
                battle_stats:pick(t.battle_stats, [
                    'rank_match_play_count','casual_match_play_count','battle_hub_match_play_count','custom_room_match_play_count',
                    'corner_time','cornered_time','throw_count','throw_tech','just_parry','received_throw_count',
                    'drive_impact','drive_impact_to_drive_impact','received_drive_impact','punish_counter',
                    'received_punish_counter','drive_parry','drive_reversal','stun','received_stun',
                    'throw_drive_parry','received_throw_drive_parry','gauge_rate_sa_lv1','gauge_rate_sa_lv2',
                    'gauge_rate_sa_lv3','gauge_rate_ca','gauge_rate_drive_rush_from_cancel','gauge_rate_drive_arts',
                    'gauge_rate_drive_reversal','gauge_rate_drive_rush_from_parry','gauge_rate_drive_guard',
                    'gauge_rate_drive_impact','gauge_rate_drive_other'
                ])
            };
        }
        if (Array.isArray(p.replay_list)) {
            info.replay_list = rows(p.replay_list).map(r => {
                const side = x => ({player:{short_id:x?.player?.short_id == null ? undefined : String(x.player.short_id),
                    fighter_id:x?.player?.fighter_id},
                    character_name:x?.character_name, round_results:x?.round_results});
                return {replay_id:r.replay_id, uploaded_at:r.uploaded_at, replay_battle_type_name:r.replay_battle_type_name,
                    player1_info:side(r.player1_info), player2_info:side(r.player2_info)};
            });
        }
        if (!info.play && !info.replay_list) return null;
        return {__N_SSP:true,pageProps:info};
    })()";

    async Task<string> ReadDocument(string url)
    {
        var core = view.CoreWebView2;
        if (core.Source != url || (login ? !Profile.IsMatch(url) : url != target)) return null;
        var json = await core.ExecuteScriptAsync(Projection);
        return core.Source == url && json != "null" ? json : null;
    }

    void Confirm(object sender, EventArgs args)
    {
        if (confirming || view.CoreWebView2 == null) return;
        selected = view.CoreWebView2.Source;
        Match match = Profile.Match(selected);
        if (!match.Success) { ShowLocation(); return; }
        confirming = true;
        view.Enabled = false;
        enable.Enabled = false;
        enable.Text = "正在核对…";
        notice.Text = "正在读取所选玩家的战绩，当前资料页会保持打开。";
        try { Send(202, match.Groups[1].Value); }
        catch (IOException) { Close(); }
    }

    async Task WaitForConfirmation()
    {
        var reader = new StreamReader(input, Encoding.ASCII, false);
        while (!IsDisposed) {
            string result = await Task.Run(() => reader.ReadLine());
            if (result == null || IsDisposed) return;
            if (!confirming) continue;
            if (result == "ready") {
                Match match = Profile.Match(view.CoreWebView2.Source);
                if (match.Success && selected == view.CoreWebView2.Source) {
                    Send(204, match.Groups[1].Value);
                } else {
                    Send(409, "");
                }
                continue;
            }
            if (result == "saved") return;

            // The owner stays on the same document. Only their next click can submit again.
            confirming = false;
            view.Enabled = true;
            enable.Text = "重新验证";
            enable.Enabled = Profile.IsMatch(view.CoreWebView2.Source);
            switch (result) {
                case "login": notice.Text = "官网需要登录。请在此窗口完成登录，再打开「资料」验证。"; break;
                case "denied": notice.Text = "官网拒绝读取（403）。已保留当前页，请先确认官网访问权限。"; break;
                case "limited": notice.Text = "官网暂时限制访问（429）。已保留当前页，请稍后再验证。"; break;
                case "redirect": notice.Text = "资料读取遇到跳转。请确认此页仍已登录并显示战绩。"; break;
                case "missing": notice.Text = "未找到所选玩家的资料。请核对当前资料页。"; break;
                case "storage": notice.Text = "已读到资料，但保存失败。请检查目录写入权限，再点重新验证。"; break;
                case "changed": notice.Text = "所选资料或登录状态已变化。请确认当前页面后重新验证。"; break;
                case "mismatch": notice.Text = "还未读取到匹配的战绩。已保留本页，请核对玩家后重新验证。"; break;
                case "invalid": notice.Text = "未读到完整的战绩数据。已保留本页，加载完成后可重新验证。"; break;
                default: notice.Text = "读取暂时失败。已保留本页，请检查连接后重新验证。"; break;
            }
        }
    }

    async Task LoadPage(string command)
    {
        var bits = command.Split(' ');
        target = Root + "/profile/" + bits[1];
        if (bits[0] == "season") target += "?season=" + bits[2];
        if (bits[0] == "matches") target += "/battlelog" + (bits[2] == "1" ? "" : "?page=" + bits[2]);
        var core = view.CoreWebView2;
        pending = new TaskCompletionSource<int>(TaskCreationOptions.RunContinuationsAsynchronously);
        var request = core.Environment.CreateWebResourceRequest(target, "GET", null, "Cache-Control: no-cache\r\n");
        core.NavigateWithWebResourceRequest(request);
        Task<int> signal = pending.Task;
        int status = await Task.WhenAny(signal, Task.Delay(16000)) == signal ? signal.Result : 504;
        pending = null;
        if (IsDisposed) return;
        if (status == 504) core.Stop();
        if (status == 200 && core.Source != target) status = 302;
        string result = status == 200 ? await ReadDocument(target) : null;
        if (result == "401" || result == "403" || result == "429") {
            status = Int32.Parse(result);
            result = null;
        }
        if (status == 200 && String.IsNullOrEmpty(result)) status = 422;
        target = null;
        Send(status, result);
        notice.Text = status == 200 ? "资料读取完成。窗口可以保持最小化。" :
            "本次访问未完成，未切换线路或重复请求。";
    }

    void Send(int status, string result)
    {
        byte[] bytes = Encoding.UTF8.GetBytes(result ?? "");
        if (bytes.Length > MaxBytes) { status = 413; bytes = new byte[0]; }
        var head = Encoding.ASCII.GetBytes(status + " " + bytes.Length + "\n");
        output.Write(head, 0, head.Length);
        output.Write(bytes, 0, bytes.Length);
        output.Flush();
    }
}
