using System;
using System.Windows.Forms;
using Microsoft.Web.WebView2.WinForms;
using Microsoft.Web.WebView2.Core;
class Login {
    [STAThread]
    static int Main() {
        Uri uri;
        if (!Uri.TryCreate(Console.ReadLine(),UriKind.Absolute,out uri) ||
            uri.Scheme!="https" || uri.Host!="auth.meta.com") return 1;
        Application.EnableVisualStyles();
        using (var form = new Form {Width=560, Height=760, Text="Meta sign-in"}) {
            var view = new WebView2 { Dock=DockStyle.Fill };
            form.Controls.Add(view);
            var origin = new Label {Dock=DockStyle.Top,Height=30,Text="https://auth.meta.com"};
            form.Controls.Add(origin);
            string result=null;
            form.Shown += async (sender,args) => {
                try {
                    var env = await CoreWebView2Environment.CreateAsync(null,
                        System.IO.Path.Combine(AppDomain.CurrentDomain.BaseDirectory,"profile"), null);
                    await view.EnsureCoreWebView2Async(env);
                    var web=view.CoreWebView2;
                    web.Settings.IsWebMessageEnabled=false;
                    web.Settings.AreDevToolsEnabled=false;
                    web.LaunchingExternalUriScheme += (s,e) => {
                        e.Cancel=true;
                        Uri dest;
                        if (Uri.TryCreate(e.Uri,UriKind.Absolute,out dest) && (dest.Scheme=="fb-viewapp" || dest.Scheme=="oculus") && dest.Host=="frl_login") {
                            result=e.Uri;
                            form.BeginInvoke(new Action(form.Close));
                        }
                    };
                    web.NavigationStarting += (s,e) => {
                        Uri dest;
                        if (!Uri.TryCreate(e.Uri,UriKind.Absolute,out dest)) {e.Cancel=true;return;}
                        if ((dest.Scheme=="fb-viewapp" || dest.Scheme=="oculus") && dest.Host=="frl_login") {
                            e.Cancel=true;
                            result=e.Uri;
                            form.BeginInvoke(new Action(form.Close));
                        } else if (dest.Scheme!="https") {e.Cancel=true;}
                        else {origin.Text=dest.GetLeftPart(UriPartial.Authority);}
                    };
                    web.NewWindowRequested += (s,e) => {e.Handled=true;web.Navigate(e.Uri);};
                    web.Navigate(uri.AbsoluteUri);
                } catch {form.Close();}
            };
            Application.Run(form);
            if (result==null) return 2;
            Console.WriteLine(result);
            return 0;
        }
    }
}
