# 母艦のバッテリー見張り（battery-watch）

母艦（hironoMacBook-Pro）が電池切れで止まる前に知らせるための見張りです。launchd から5分おきに動きます。

## 何を知らせるか

| 状況 | 通知 | 繰り返し |
|---|---|---|
| AC が外れてバッテリー駆動になった | 急ぎ | 外れるたび |
| AC に戻った | 普通 | 戻るたび |
| バッテリー駆動中に残量 30% 以下 | 普通（15% 以下は急ぎ） | さらに 10% 下がるごと |
| AC 接続中なのに60分で 5% 以上減った（充電器の出力不足） | 急ぎ | 1日1回 |
| 充電器が 60W 未満 | 普通 | 1日1回 |
| スリープ無効（`SleepDisabled 1`）が外れた | 普通 | 1日1回 |

過去の前例（9/26〜28 に 20W 充電器で 100%→6%、9/20 の再起動でスリープ無効が戻って寝た）を拾えるように決めています。

## 入れ方（母艦の上で）

```sh
cp battery-watch.py ~/bin/battery-watch.py && chmod +x ~/bin/battery-watch.py
mkdir -p ~/.config/battery-watch
cp com.hirotaku.battery-watch.plist ~/Library/LaunchAgents/
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.hirotaku.battery-watch.plist
```

動作確認:

```sh
python3 ~/bin/battery-watch.py --status   # 今の値（残量・電源・充電器W・スリープ無効）
python3 ~/bin/battery-watch.py --test     # 通知のテストを1通
```

## 通知先

`~/.config/battery-watch/config.json` の `notify_cmd` に、スマホへ届く通知コマンドを書きます。`{msg}` が本文、`{level}` が `urgent` / `normal` に置き換わります。

```json
{ "notify_cmd": ["/usr/bin/python3", "/Users/hiro/bin/<通知スクリプト>", "{msg}"] }
```

母艦では、急ぎの通知は ntfy（`~/bin/dash-push.py` の ntfy_urgent）と母艦アプリに出す決まりです（11/17）。その呼び出し方に合わせて設定してください。未設定のときは Mac の通知センターに出すだけなので、スマホには届きません。

閾値（`low_pct`、`critical_pct`、`min_adapter_w` など）も同じファイルで上書きできます。

## 記録

- `~/.config/battery-watch/last.json`: 最新の測定値。Drive の写し（state-export）に載せれば、外からも残量が見えます。
- `~/.config/battery-watch/log.jsonl`: 測定と通知の履歴。
