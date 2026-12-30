using System;
using System.Collections.Generic;
using System.Threading;
using Windows.Devices.Bluetooth.Advertisement;
class Scan {
    static int Main() {
        try {
            var names = new HashSet<string>();
            var w = new BluetoothLEAdvertisementWatcher();
            string error = "";
            w.Stopped += (src, e) => {error = e.Error.ToString();};
            w.ScanningMode = BluetoothLEScanningMode.Active;
            w.Received += (src, e) => {
                var n = e.Advertisement.LocalName ?? "";
                if(n.StartsWith("Meta Band",StringComparison.OrdinalIgnoreCase) ||
                   n.StartsWith("Meta Neural Band",StringComparison.OrdinalIgnoreCase)) {
                    lock (names) if(names.Add(n)) Console.WriteLine(n+"   "+e.RawSignalStrengthInDBm+" dBm");
                }
            };
            w.Start();
            Thread.Sleep(7000);
            var status = w.Status;
            w.Stop();
            if(status!=BluetoothLEAdvertisementWatcherStatus.Started) {
                Console.WriteLine("Windows scan: "+status+" "+error+". Check the Bluetooth switch and app access.");
                return 1;
            }
            lock(names) if(names.Count==0) Console.WriteLine("No Meta Band advertisement seen. Check pairing mode and try again.");
            return 0;
        } catch(Exception ex) {
            Console.WriteLine("Windows scan unavailable: "+ex.Message);
            return 1;
        }
    }
}


