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
        private const uint ShareRead = 1;
        private const uint OpenExisting = 3;
        private const uint BackupSemantics = 0x02000000;
        private const uint OpenReparsePoint = 0x00200000;
        private const uint DirectoryAttribute = 0x10;
        private const uint ReparsePointAttribute = 0x400;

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
    }
}
