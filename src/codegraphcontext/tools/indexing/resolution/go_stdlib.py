# src/codegraphcontext/tools/indexing/resolution/go_stdlib.py
"""Declarations of the standard library that hand a type of the program back to it.

The standard library is not a part of an indexed repository. Most of it returns types of its own,
which have no node in the graph, but `slices.Collect(users)` or `cache.Load()` of an
`atomic.Pointer[Cache]` give the program's own type, and a method may be called on that. And an
interface of the program may embed one of the library, `io.Closer`, whose methods belong to it then, and a
struct may embed a `sync.Mutex`. Interfaces and structs that programs embed are here with all their methods. And a few
constants and constraints that the types of a program are made with: `[sha256.Size]byte`, `[K cmp.Ordered]`.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Optional

from ....utils.tree_sitter_manager import get_tree_sitter_manager
from ...languages.go_type_facts import go_type_facts

# The packages of Go 1.27, which the go command prefers to a directory of the name in a GOPATH.
STANDARD_PACKAGES = frozenset(
    """
    archive/tar archive/zip bufio bytes cmp compress/bzip2 compress/flate compress/gzip compress/lzw compress/zlib
    container/heap container/list container/ring context crypto crypto/aes crypto/cipher crypto/des crypto/dsa
    crypto/ecdh crypto/ecdsa crypto/ed25519 crypto/elliptic crypto/fips140 crypto/hkdf crypto/hmac crypto/hpke
    crypto/md5 crypto/mldsa crypto/mlkem crypto/mlkem/mlkemtest crypto/pbkdf2 crypto/rand crypto/rc4 crypto/rsa
    crypto/sha1 crypto/sha256 crypto/sha3 crypto/sha512 crypto/subtle crypto/tls crypto/x509 crypto/x509/pkix
    database/sql database/sql/driver debug/buildinfo debug/dwarf debug/elf debug/gosym debug/macho debug/pe
    debug/plan9obj embed encoding encoding/ascii85 encoding/asn1 encoding/base32 encoding/base64 encoding/binary
    encoding/csv encoding/gob encoding/hex encoding/json encoding/json/jsontext encoding/json/v2 encoding/pem
    encoding/xml errors expvar flag fmt go/ast go/build go/build/constraint go/constant go/doc go/doc/comment go/format
    go/importer go/parser go/printer go/scanner go/token go/types go/version hash hash/adler32 hash/crc32 hash/crc64
    hash/fnv hash/maphash html html/template image image/color image/color/palette image/draw image/gif image/jpeg
    image/png index/suffixarray io io/fs io/ioutil iter log log/slog log/syslog maps math math/big math/bits math/cmplx
    math/rand math/rand/v2 mime mime/multipart mime/quotedprintable net net/http net/http/cgi net/http/cookiejar
    net/http/fcgi net/http/httptest net/http/httptrace net/http/httputil net/http/pprof net/mail net/netip net/rpc
    net/rpc/jsonrpc net/smtp net/textproto net/url os os/exec os/signal os/user path path/filepath plugin reflect regexp
    regexp/syntax runtime runtime/cgo runtime/coverage runtime/debug runtime/metrics runtime/pprof runtime/race
    runtime/trace slices sort strconv strings structs sync sync/atomic syscall testing testing/cryptotest testing/fstest
    testing/iotest testing/quick testing/slogtest testing/synctest text/scanner text/tabwriter text/template
    text/template/parse time time/tzdata unicode unicode/utf16 unicode/utf8 unique unsafe uuid weak
    """.split()
)

_IMPORT = re.compile(r'^import "(.+)"$', re.MULTILINE)
_SOURCES = {
    "bytes": """
import "io"
type Buffer struct{}
func (b *Buffer) Available() int
func (b *Buffer) AvailableBuffer() []byte
func (b *Buffer) Bytes() []byte
func (b *Buffer) Cap() int
func (b *Buffer) Grow(n int)
func (b *Buffer) Len() int
func (b *Buffer) Next(n int) []byte
func (b *Buffer) Peek(n int) ([]byte, error)
func (b *Buffer) Read(p []byte) (n int, err error)
func (b *Buffer) ReadByte() (byte, error)
func (b *Buffer) ReadBytes(delim byte) (line []byte, err error)
func (b *Buffer) ReadFrom(r io.Reader) (n int64, err error)
func (b *Buffer) ReadRune() (r rune, size int, err error)
func (b *Buffer) ReadString(delim byte) (line string, err error)
func (b *Buffer) Reset()
func (b *Buffer) String() string
func (b *Buffer) Truncate(n int)
func (b *Buffer) UnreadByte() error
func (b *Buffer) UnreadRune() error
func (b *Buffer) Write(p []byte) (n int, err error)
func (b *Buffer) WriteByte(c byte) error
func (b *Buffer) WriteRune(r rune) (n int, err error)
func (b *Buffer) WriteString(s string) (n int, err error)
func (b *Buffer) WriteTo(w io.Writer) (n int64, err error)""",
    "cmp": """
type Ordered interface {
	~int | ~int8 | ~int16 | ~int32 | ~int64 | ~uint | ~uint8 | ~uint16 | ~uint32 | ~uint64 | ~uintptr | ~float32 |
		~float64 | ~string
}
func Or[T comparable](vals ...T) T""",
    "container/heap": """
import "sort"
type Interface interface { sort.Interface; Push(x any); Pop() any }""",
    "context": """
import "time"
type Context interface {
	Deadline() (deadline time.Time, ok bool)
	Done() <-chan struct{}
	Err() error
	Value(key any) any
}""",
    "crypto/md5": """
const Size = 16""",
    "crypto/sha1": """
const Size = 20""",
    "crypto/sha256": """
const (Size = 32; Size224 = 28)""",
    "crypto/sha512": """
const (Size = 64; Size224 = 28; Size256 = 32; Size384 = 48)""",
    "database/sql/driver": """
type Valuer interface{ Value() (Value, error) }""",
    "encoding": """
type BinaryMarshaler interface{ MarshalBinary() (data []byte, err error) }
type BinaryUnmarshaler interface{ UnmarshalBinary(data []byte) error }
type TextMarshaler interface{ MarshalText() (text []byte, err error) }
type TextUnmarshaler interface{ UnmarshalText(text []byte) error }""",
    "encoding/json": """
type Marshaler interface{ MarshalJSON() ([]byte, error) }
type Unmarshaler interface{ UnmarshalJSON([]byte) error }""",
    "errors": """
func AsType[E error](err error) (E, bool)""",
    "flag": """
type Value interface { String() string; Set(string) error }""",
    "fmt": """
type GoStringer interface{ GoString() string }
type Stringer interface{ String() string }""",
    "hash": """
import "io"
type Hash interface { io.Writer; Sum(b []byte) []byte; Reset(); Size() int; BlockSize() int }
type Hash32 interface { Hash; Sum32() uint32 }
type Hash64 interface { Hash; Sum64() uint64 }""",
    "io": """
type Reader interface{ Read(p []byte) (n int, err error) }
type Writer interface{ Write(p []byte) (n int, err error) }
type Closer interface{ Close() error }
type Seeker interface{ Seek(offset int64, whence int) (int64, error) }
type ReadWriter interface { Reader; Writer }
type ReadCloser interface { Reader; Closer }
type WriteCloser interface { Writer; Closer }
type ReadWriteCloser interface { Reader; Writer; Closer }
type ReadSeeker interface { Reader; Seeker }
type ReadSeekCloser interface { Reader; Seeker; Closer }
type WriteSeeker interface { Writer; Seeker }
type ReadWriteSeeker interface { Reader; Writer; Seeker }
type ReaderAt interface{ ReadAt(p []byte, off int64) (n int, err error) }
type WriterAt interface{ WriteAt(p []byte, off int64) (n int, err error) }
type ReaderFrom interface{ ReadFrom(r Reader) (n int64, err error) }
type WriterTo interface{ WriteTo(w Writer) (n int64, err error) }
type StringWriter interface{ WriteString(s string) (n int, err error) }
type ByteReader interface{ ReadByte() (byte, error) }
type ByteWriter interface{ WriteByte(c byte) error }
type ByteScanner interface { ByteReader; UnreadByte() error }
type RuneReader interface{ ReadRune() (r rune, size int, err error) }
type RuneScanner interface { RuneReader; UnreadRune() error }""",
    "io/fs": """
import "time"
type FileMode uint32
func (m FileMode) IsDir() bool
func (m FileMode) IsRegular() bool
func (m FileMode) Perm() FileMode
func (m FileMode) String() string
func (m FileMode) Type() FileMode
type FileInfo interface { Name() string; Size() int64; Mode() FileMode; ModTime() time.Time; IsDir() bool; Sys() any }
type DirEntry interface { Name() string; IsDir() bool; Type() FileMode; Info() (FileInfo, error) }
type File interface { Stat() (FileInfo, error); Read([]byte) (int, error); Close() error }
type FS interface{ Open(name string) (File, error) }
type ReadDirFile interface { File; ReadDir(n int) ([]DirEntry, error) }
type ReadDirFS interface { FS; ReadDir(name string) ([]DirEntry, error) }
type ReadFileFS interface { FS; ReadFile(name string) ([]byte, error) }
type StatFS interface { FS; Stat(name string) (FileInfo, error) }""",
    "iter": """
type Seq[V any] func(yield func(V) bool)
type Seq2[K, V any] func(yield func(K, V) bool)""",
    "log/slog": """
import "context"
type Handler interface {
	Enabled(context.Context, Level) bool
	Handle(context.Context, Record) error
	WithAttrs(attrs []Attr) Handler
	WithGroup(name string) Handler
}""",
    "maps": """
import "iter"
func All[Map ~map[K]V, K comparable, V any](m Map) iter.Seq2[K, V]
func Clone[M ~map[K]V, K comparable, V any](m M) M
func Collect[K comparable, V any](seq iter.Seq2[K, V]) map[K]V
func Keys[Map ~map[K]V, K comparable, V any](m Map) iter.Seq[K]
func Values[Map ~map[K]V, K comparable, V any](m Map) iter.Seq[V]""",
    "net": """
import "time"
type Addr interface { Network() string; String() string }
type Conn interface {
	Read(b []byte) (n int, err error)
	Write(b []byte) (n int, err error)
	Close() error
	LocalAddr() Addr
	RemoteAddr() Addr
	SetDeadline(t time.Time) error
	SetReadDeadline(t time.Time) error
	SetWriteDeadline(t time.Time) error
}
type Error interface { error; Timeout() bool; Temporary() bool }
type Listener interface { Accept() (Conn, error); Close() error; Addr() Addr }
type PacketConn interface {
	ReadFrom(p []byte) (n int, addr Addr, err error)
	WriteTo(p []byte, addr Addr) (n int, err error)
	Close() error
	LocalAddr() Addr
	SetDeadline(t time.Time) error
	SetReadDeadline(t time.Time) error
	SetWriteDeadline(t time.Time) error
}""",
    "net/http": """
import "bufio"
import "io"
import "io/fs"
import "net"
type File interface { io.Closer; io.Reader; io.Seeker; Readdir(count int) ([]fs.FileInfo, error); Stat() (fs.FileInfo, error) }
type FileSystem interface{ Open(name string) (File, error) }
type Flusher interface{ Flush() }
type Handler interface{ ServeHTTP(ResponseWriter, *Request) }
type Hijacker interface{ Hijack() (net.Conn, *bufio.ReadWriter, error) }
type ResponseWriter interface { Header() Header; Write([]byte) (int, error); WriteHeader(statusCode int) }
type RoundTripper interface{ RoundTrip(*Request) (*Response, error) }""",
    "net/rpc": """
import "io"
import "net"
import "net/http"
type Call struct { ServiceMethod string; Args any; Reply any; Error error; Done chan *Call }
type Client struct{}
func Dial(network, address string) (*Client, error)
func DialHTTP(network, address string) (*Client, error)
func DialHTTPPath(network, address, path string) (*Client, error)
func NewClient(conn io.ReadWriteCloser) *Client
func NewClientWithCodec(codec ClientCodec) *Client
func (client *Client) Call(serviceMethod string, args any, reply any) error
func (client *Client) Close() error
func (client *Client) Go(serviceMethod string, args any, reply any, done chan *Call) *Call
type ClientCodec interface {
	WriteRequest(*Request, any) error; ReadResponseHeader(*Response) error; ReadResponseBody(any) error; Close() error
}
type Request struct { ServiceMethod string; Seq uint64 }
type Response struct { ServiceMethod string; Seq uint64; Error string }
type Server struct{}
func NewServer() *Server
func Register(rcvr any) error
func RegisterName(name string, rcvr any) error
func (server *Server) Accept(lis net.Listener)
func (server *Server) HandleHTTP(rpcPath, debugPath string)
func (server *Server) Register(rcvr any) error
func (server *Server) RegisterName(name string, rcvr any) error
func (server *Server) ServeCodec(codec ServerCodec)
func (server *Server) ServeConn(conn io.ReadWriteCloser)
func (server *Server) ServeHTTP(w http.ResponseWriter, req *http.Request)
func (server *Server) ServeRequest(codec ServerCodec) error
type ServerCodec interface {
	ReadRequestHeader(*Request) error; ReadRequestBody(any) error; WriteResponse(*Response, any) error; Close() error
}
type ServerError string
func (e ServerError) Error() string""",
    "os": """
import "io/fs"
type Signal interface { String() string; Signal() }
type DirEntry = fs.DirEntry
type FileInfo = fs.FileInfo
type FileMode = fs.FileMode""",
    "slices": """
import "iter"
func All[Slice ~[]E, E any](s Slice) iter.Seq2[int, E]
func AppendSeq[Slice ~[]E, E any](s Slice, seq iter.Seq[E]) Slice
func Backward[Slice ~[]E, E any](s Slice) iter.Seq2[int, E]
func Chunk[Slice ~[]E, E any](s Slice, n int) iter.Seq[Slice]
func Clip[S ~[]E, E any](s S) S
func Clone[S ~[]E, E any](s S) S
func Collect[E any](seq iter.Seq[E]) []E
func Compact[S ~[]E, E comparable](s S) S
func CompactFunc[S ~[]E, E any](s S, eq func(E, E) bool) S
func Concat[S ~[]E, E any](slices ...S) S
func Delete[S ~[]E, E any](s S, i, j int) S
func DeleteFunc[S ~[]E, E any](s S, del func(E) bool) S
func Grow[S ~[]E, E any](s S, n int) S
func Insert[S ~[]E, E any](s S, i int, v ...E) S
func Max[S ~[]E, E any](x S) E
func MaxFunc[S ~[]E, E any](x S, cmp func(a, b E) int) E
func Min[S ~[]E, E any](x S) E
func MinFunc[S ~[]E, E any](x S, cmp func(a, b E) int) E
func Repeat[S ~[]E, E any](x S, count int) S
func Replace[S ~[]E, E any](s S, i, j int, v ...E) S
func Sorted[E any](seq iter.Seq[E]) []E
func SortedFunc[E any](seq iter.Seq[E], cmp func(E, E) int) []E
func SortedStableFunc[E any](seq iter.Seq[E], cmp func(E, E) int) []E
func Values[Slice ~[]E, E any](s Slice) iter.Seq[E]""",
    "sort": """
type Interface interface { Len() int; Less(i, j int) bool; Swap(i, j int) }""",
    "sync": """
type Locker interface { Lock(); Unlock() }
type Mutex struct{}
func (m *Mutex) Lock()
func (m *Mutex) TryLock() bool
func (m *Mutex) Unlock()
type Once struct{}
func (o *Once) Do(f func())
type RWMutex struct{}
func (rw *RWMutex) Lock()
func (rw *RWMutex) RLock()
func (rw *RWMutex) RLocker() Locker
func (rw *RWMutex) RUnlock()
func (rw *RWMutex) TryLock() bool
func (rw *RWMutex) TryRLock() bool
func (rw *RWMutex) Unlock()
type WaitGroup struct{}
func (wg *WaitGroup) Add(delta int)
func (wg *WaitGroup) Done()
func (wg *WaitGroup) Go(f func())
func (wg *WaitGroup) Wait()
func OnceValue[T any](f func() T) func() T
func OnceValues[T1, T2 any](f func() (T1, T2)) func() (T1, T2)""",
    "sync/atomic": """
type Pointer[T any] struct{}
func (x *Pointer[T]) CompareAndSwap(old, new *T) (swapped bool)
func (x *Pointer[T]) Load() *T
func (x *Pointer[T]) Store(val *T)
func (x *Pointer[T]) Swap(new *T) (old *T)""",
    "unique": """
type Handle[T comparable] struct{}
func Make[T comparable](value T) Handle[T]
func (h Handle[T]) Value() T""",
    "weak": """
type Pointer[T any] struct{}
func Make[T any](ptr *T) Pointer[T]
func (p Pointer[T]) Value() *T""",
}


def go_standard_package(import_path: str) -> Optional[Dict[str, Any]]:
    """The file data, as far as `GoTypes` reads it, of a standard package with such declarations."""
    source = _SOURCES.get(import_path)
    if source is None:
        return None
    name = import_path.rpartition("/")[2]
    text = f"package {name}\n{source}\n".encode()
    facts, _ = go_type_facts(get_tree_sitter_manager().create_parser("go").parse(text).root_node, text)
    imports = [{"source": path, "alias": None} for path in _IMPORT.findall(source)]
    return {"package_name": name, "imports": imports, "go_types": facts}
