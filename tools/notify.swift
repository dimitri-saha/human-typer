// Shows a notification as the app bundle this binary sits in, so it comes from Human Typer
// (with its icon) rather than Script Editor, which is what osascript notifications show.
//   notify <message> [title]
// NSUserNotification is deprecated, but its replacement refuses apps that aren't signed by a
// registered developer, and this one isn't.
import AppKit

// Notification Center only shows the app's icon once macOS knows the app, and the
// Homebrew copy is never opened from Finder, so register it here.
LSRegisterURL(Bundle.main.bundleURL as CFURL, false)

let args = CommandLine.arguments
let note = NSUserNotification()
note.title = args.count > 2 ? args[2] : "Human Typer"
note.informativeText = args.count > 1 ? args[1] : ""
NSUserNotificationCenter.default.deliver(note)
RunLoop.main.run(until: Date().addingTimeInterval(0.5))   // give it time to hand the note over
