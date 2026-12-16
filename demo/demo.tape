# The README demo: `make demo` renders this to demo/demo.gif.
Output demo/demo.gif
Require lc
Set Shell bash
Set FontSize 15
Set Width 1400
Set Height 760
Set Padding 20
Set Theme "Catppuccin Mocha"
Set TypingSpeed 18ms

Hide
Type "export LITCRITIC_HOME=/tmp/lc-demo PS1='$ ' && rm -rf $LITCRITIC_HOME && clear"
Enter
Show

Type "# A public-domain novel becomes a workspace of stable paragraph anchors:"
Enter
Type `lc init jekyll --title "Strange Case of Dr Jekyll and Mr Hyde" --language en --author "R. L. Stevenson"`
Sleep 400ms
Enter
Sleep 1.5s
Type "lc ingest --workspace jekyll corpus/jekyll-hyde/text.txt"
Sleep 400ms
Enter
Sleep 2s
Type "lc anchor --workspace jekyll"
Sleep 400ms
Enter
Sleep 2s

Hide
Ctrl+L
Show
Type "# Read it the way an editor would: contents, then every mention of a name."
Enter
Type "lc show --workspace jekyll | head -7"
Sleep 400ms
Enter
Sleep 2.5s
Type `lc find --workspace jekyll '"Edward Hyde"' | head -5 | cut -c1-135`
Sleep 400ms
Enter
Sleep 3.5s

Hide
Ctrl+L
Show
Type "# Deterministic metrics, no LLM needed:"
Enter
Type "lc metrics --workspace jekyll"
Sleep 400ms
Enter
Sleep 4s
