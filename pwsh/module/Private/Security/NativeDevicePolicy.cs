using System;
using System.ComponentModel;
using System.Runtime.InteropServices;

namespace Pds.Security
{
    public static class NativeDevicePolicy
    {
        [DllImport("netapi32.dll", CharSet = CharSet.Unicode, ExactSpelling = true)]
        [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
        private static extern int NetGetJoinInformation(IntPtr server, out IntPtr name, out int joinStatus);

        [DllImport("netapi32.dll", ExactSpelling = true)]
        [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
        private static extern int NetApiBufferFree(IntPtr buffer);

        [DllImport("mdmregistration.dll", ExactSpelling = true)]
        [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
        private static extern int IsDeviceRegisteredWithManagement([MarshalAs(UnmanagedType.Bool)] out bool registered, uint capacity, IntPtr upn);

        public static int ReadDomainJoinStatus()
        {
            IntPtr name = IntPtr.Zero;
            int status;
            int result = NetGetJoinInformation(IntPtr.Zero, out name, out status);
            try
            {
                if (result != 0)
                    throw new Win32Exception(result);
                if (status < 0 || status > 3)
                    throw new InvalidOperationException("Unknown native join status.");
                // The native name buffer can contain a domain or workgroup name.
                // PDS needs only the classification and never copies that name.
                return status;
            }
            finally
            {
                if (name != IntPtr.Zero)
                    NetApiBufferFree(name);
            }
        }

        public static bool ReadMdmRegistration()
        {
            bool registered;
            // Request only the registration flag. Do not request the UPN.
            int result = IsDeviceRegisteredWithManagement(out registered, 0, IntPtr.Zero);
            if (result != 0)
                throw new ExternalException("MDM registration query failed.", result);
            return registered;
        }
    }
}
