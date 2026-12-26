import AppKit
import WebKit
import Foundation
final class Probe: NSObject, WKNavigationDelegate {
 let html: String
 let output: String
 var result = 1
 let web: WKWebView
 init(_ html:String,_ output:String) {
  self.html=html;self.output=output
  let config=WKWebViewConfiguration();config.websiteDataStore = .nonPersistent()
  let width = CommandLine.arguments.count > 3 ? Int(CommandLine.arguments[3]) ?? 580 : 580
  let height = CommandLine.arguments.count > 4 ? Int(CommandLine.arguments[4]) ?? 500 : 500
  web=WKWebView(frame:NSRect(x:0,y:0,width:width,height:height),configuration:config)
  super.init()
  web.navigationDelegate=self
 }
 func start(){web.loadHTMLString(html.replacingOccurrences(of:"<head>",with:"<head><meta http-equiv=\"Content-Security-Policy\" content=\"connect-src 'none'; img-src data: 'self'\">"),baseURL:nil)}
 func webView(_ webView:WKWebView,didFinish navigation:WKNavigation!) {
  web.evaluateJavaScript("dlgProblem('Could not confirm the job', 'A synthetic error from an unavailable drive. '.repeat(130)); true") { _,e in
   if let e=e{print(e);NSApplication.shared.stop(nil);return}
   DispatchQueue.main.asyncAfter(deadline:.now()+0.3){
    self.web.evaluateJavaScript("JSON.stringify({height:innerHeight,dlg:document.getElementById('dlg').getBoundingClientRect().toJSON(),action:document.querySelector('#dlg-acts button').getBoundingClientRect().toJSON()})") { value,error in
     print(value ?? error as Any)
     if let value=value as? String,let d=value.data(using:.utf8),let json=try? JSONSerialization.jsonObject(with:d) as? [String:Any],let a=json["action"] as? [String:Double], let height=json["height"] as? Double, a["bottom"]!<=height && a["top"]!>=0 {self.result=0}
     self.web.takeSnapshot(with:nil){image,error in
      if let image=image, let tiff=image.tiffRepresentation,let rep=NSBitmapImageRep(data:tiff),let png=rep.representation(using:.png,properties:[:]){try? png.write(to: URL(fileURLWithPath:self.output))}
      self.web.evaluateJavaScript("document.querySelector('#dlg-acts button').click(); !dlg.open") { value,error in
       if (value as? Bool) != true {self.result=1}
       exit(Int32(self.result))
      }
     }
    }
   }
  }
 }
}
let app=NSApplication.shared
app.setActivationPolicy(.prohibited)
let path=CommandLine.arguments[1],out=CommandLine.arguments[2]
let probe=Probe(try String(contentsOfFile:path,encoding:.utf8),out)
probe.start()
DispatchQueue.main.asyncAfter(deadline:.now()+12){print("timeout");exit(2)}
app.run()
