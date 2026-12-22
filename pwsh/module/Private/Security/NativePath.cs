using System;
using System.ComponentModel;
using System.IO;
using System.Runtime.InteropServices;
using Microsoft.Win32.SafeHandles;

namespace Pds.Security
{
    // Hold each validated directory without write/delete sharing and open the
    // final component without following reparse points. Calls are Windows-only.
    public static class NativePath
    {
        private const uint ReadAttributes = 0x80;
        private const uint GenericRead = 0x80000000;
        private const uint GenericWrite = 0x40000000;
        private const uint CreateNew = 1;
        private const uint ShareRead = 1;
        private const uint OpenExisting = 3;
        private const uint BackupSemantics = 0x02000000;
        private const uint OpenReparsePoint = 0x00200000;
        private const uint DirectoryAttribute = 0x10;
        private const uint ReparsePointAttribute = 0x400;

        [StructLayout(LayoutKind.Sequential)]
        private struct SecurityAttributes
        {
            public uint Length;
            public IntPtr SecurityDescriptor;
            [MarshalAs(UnmanagedType.Bool)]
            public bool InheritHandle;
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct FileTime
        {
            public uint Low;
            public uint High;
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct FileInformation
        {
            public uint Attributes;
            public FileTime Creation;
            public FileTime LastAccess;
            public FileTime LastWrite;
            public uint VolumeSerial;
            public uint SizeHigh;
            public uint SizeLow;
            public uint Links;
            public uint IndexHigh;
            public uint IndexLow;
        }

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true, ExactSpelling = true)]
        private static extern SafeFileHandle CreateFileW(string path, uint access, uint share,
            IntPtr attributes, uint disposition, uint flags, IntPtr template);

        [DllImport("kernel32.dll", SetLastError = true)]
        [return: MarshalAs(UnmanagedType.Bool)]
        private static extern bool GetFileInformationByHandle(SafeFileHandle handle, out FileInformation information);

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true, ExactSpelling = true)]
        [return: MarshalAs(UnmanagedType.Bool)]
        private static extern bool CreateDirectoryW(string path, IntPtr attributes);

        [DllImport("kernel32.dll", EntryPoint = "CreateDirectoryW", CharSet = CharSet.Unicode, SetLastError = true, ExactSpelling = true)]
        [return: MarshalAs(UnmanagedType.Bool)]
        private static extern bool CreateSecuredDirectoryW(string path, ref SecurityAttributes attributes);

        [DllImport("kernel32.dll", EntryPoint = "CreateFileW", CharSet = CharSet.Unicode, SetLastError = true, ExactSpelling = true)]
        private static extern SafeFileHandle CreateSecuredFileW(string path, uint access, uint share,
            ref SecurityAttributes attributes, uint disposition, uint flags, IntPtr template);

        [DllImport("advapi32.dll", CharSet = CharSet.Unicode, SetLastError = true, ExactSpelling = true)]
        [return: MarshalAs(UnmanagedType.Bool)]
        private static extern bool ConvertStringSecurityDescriptorToSecurityDescriptorW(string descriptor,
            uint revision, out IntPtr securityDescriptor, out uint size);

        [DllImport("kernel32.dll")]
        private static extern IntPtr LocalFree(IntPtr memory);

        private static SecurityAttributes Security(string descriptor)
        {
            IntPtr memory;
            uint size;
            if (!ConvertStringSecurityDescriptorToSecurityDescriptorW(descriptor, 1, out memory, out size))
                throw new Win32Exception(Marshal.GetLastWin32Error());
            return new SecurityAttributes {
                Length = (uint)Marshal.SizeOf(typeof(SecurityAttributes)),
                SecurityDescriptor = memory,
                InheritHandle = false
            };
        }

        private static FileInformation Information(SafeFileHandle handle)
        {
            FileInformation info;
            if (!GetFileInformationByHandle(handle, out info))
                throw new Win32Exception(Marshal.GetLastWin32Error());
            return info;
        }

        private static SafeFileHandle Open(string path, bool directory, bool exclusive)
        {
            uint access = directory ? ReadAttributes : GenericRead;
            uint flags = OpenReparsePoint | (directory ? BackupSemantics : 0);
            SafeFileHandle handle = CreateFileW(path, access, exclusive ? 0 : ShareRead,
                IntPtr.Zero, OpenExisting, flags, IntPtr.Zero);
            if (handle.IsInvalid)
            {
                int error = Marshal.GetLastWin32Error();
                handle.Dispose();
                throw new Win32Exception(error);
            }
            try
            {
                FileInformation info = Information(handle);
                bool isDirectory = (info.Attributes & DirectoryAttribute) != 0;
                if ((info.Attributes & ReparsePointAttribute) != 0 || isDirectory != directory || (!directory && info.Links != 1))
                    throw new IOException("Unsafe directory, reparse point or linked file.");
                return handle;
            }
            catch
            {
                handle.Dispose();
                throw;
            }
        }

        public static SafeFileHandle HoldDirectory(string path)
        {
            return Open(path, true, false);
        }

        public static SafeFileHandle OpenInput(string path, bool exclusive)
        {
            return Open(path, false, exclusive);
        }

        public static string Identity(SafeFileHandle handle)
        {
            FileInformation info = Information(handle);
            return String.Format("{0:x8}:{1:x8}{2:x8}", info.VolumeSerial, info.IndexHigh, info.IndexLow);
        }

        public static void CreateDirectory(string path)
        {
            if (!CreateDirectoryW(path, IntPtr.Zero))
                throw new Win32Exception(Marshal.GetLastWin32Error());
        }

        // Create with the protected ACL atomically. An existing name is never
        // adopted or re-permissioned here; the caller must verify its identity.
        public static bool CreateSecuredDirectory(string path, string descriptor)
        {
            SecurityAttributes attributes = Security(descriptor);
            try
            {
                if (CreateSecuredDirectoryW(path, ref attributes))
                    return true;
                int error = Marshal.GetLastWin32Error();
                if (error == 183 || error == 80)
                    return false;
                throw new Win32Exception(error);
            }
            finally { LocalFree(attributes.SecurityDescriptor); }
        }

        public static bool CreateSecuredEmptyFile(string path, string descriptor)
        {
            SecurityAttributes attributes = Security(descriptor);
            try
            {
                using (SafeFileHandle handle = CreateSecuredFileW(path, GenericRead | GenericWrite, 0,
                    ref attributes, CreateNew, OpenReparsePoint, IntPtr.Zero))
                {
                    if (!handle.IsInvalid)
                        return true;
                    int error = Marshal.GetLastWin32Error();
                    if (error == 183 || error == 80)
                        return false;
                    throw new Win32Exception(error);
                }
            }
            finally { LocalFree(attributes.SecurityDescriptor); }
        }
    }
}
