# src/codegraphcontext/tools/indexing/resolution/csharp_library.py
"""The part of the .NET library that calls are commonly chained on, as declarations.

Code such as ``orders.Where(o => o.Paid).First().Ship()`` can only be followed when the types in
between are known. They are written here the way C# writes them and read into the same facts as
the code of a project. Nothing is ever linked to them.
"""
import re
from typing import Any, Dict, List

_DELEGATES = [
    *(f"delegate R Func<{''.join(f'T{i}, ' for i in range(n))}R>({', '.join(f'T{i} a{i}' for i in range(n))})"
      for n in range(9)),
    *(f"delegate void Action{'<' + ', '.join(f'T{i}' for i in range(n)) + '>' if n else ''}"
      f"({', '.join(f'T{i} a{i}' for i in range(n))})" for n in range(9)),
    "delegate bool Predicate<T>(T value)", "delegate int Comparison<T>(T first, T second)",
    "delegate O Converter<I, O>(I value)", "delegate void EventHandler(object sender, EventArgs e)",
    "delegate void EventHandler<E>(object sender, E e)", "delegate void ThreadStart()",
]
_TYPES = """
class Object
    string ToString()
    bool Equals(object other)
    int GetHashCode()
    Type GetType()
    static bool ReferenceEquals(object a, object b)
interface IComparable
interface IComparable<T>
interface IEquatable<T>
interface IFormattable
interface IDisposable
    void Dispose()
interface IAsyncDisposable
interface IEnumerable
interface ICollection : IEnumerable
interface IList : ICollection
interface IDictionary : ICollection
interface IEnumerable<T> : IEnumerable
    IEnumerator<T> GetEnumerator()
interface IAsyncEnumerable<T>
interface IEnumerator
    object Current
    bool MoveNext()
interface IEnumerator<T> : IEnumerator, IDisposable
    T Current
interface IQueryable<T> : IEnumerable<T>
interface IGrouping<K, T> : IEnumerable<T>
    K Key
interface ILookup<K, T> : IEnumerable<IGrouping<K, T>>
    IEnumerable<T> this[]
interface IOrderedEnumerable<T> : IEnumerable<T>
interface IReadOnlyCollection<T> : IEnumerable<T>
    int Count
interface IReadOnlyList<T> : IReadOnlyCollection<T>
    T this[]
interface ICollection<T> : IEnumerable<T>
    int Count
    void Add(T item)
    void Clear()
    bool Contains(T item)
    bool Remove(T item)
interface IList<T> : ICollection<T>
    T this[]
    int IndexOf(T item)
    void Insert(int index, T item)
    void RemoveAt(int index)
interface ISet<T> : ICollection<T>
interface IReadOnlyDictionary<K, V> : IReadOnlyCollection<KeyValuePair<K, V>>
    V this[]
    IEnumerable<K> Keys
    IEnumerable<V> Values
    bool ContainsKey(K key)
    bool TryGetValue(K key, V value)
interface IDictionary<K, V> : ICollection<KeyValuePair<K, V>>
    V this[]
    ICollection<K> Keys
    ICollection<V> Values
    bool ContainsKey(K key)
    bool TryGetValue(K key, V value)
    void Add(K key, V value)
    bool Remove(K key)
class List<T> : IList<T>, IReadOnlyList<T>, IList
    void AddRange(IEnumerable<T> items)
    T Find(Predicate<T> match)
    List<T> FindAll(Predicate<T> match)
    bool Exists(Predicate<T> match)
    bool TrueForAll(Predicate<T> match)
    void ForEach(Action<T> action)
    List<T> GetRange(int index, int count)
    T[] ToArray()
    int RemoveAll(Predicate<T> match)
    int FindIndex(Predicate<T> match)
    void Sort()
    void Sort(Comparison<T> comparison)
class Collection<T> : IList<T>, IReadOnlyList<T>, IList
class ReadOnlyCollection<T> : IList<T>, IReadOnlyList<T>, IList
class ObservableCollection<T> : Collection<T>
class HashSet<T> : ISet<T>, IReadOnlyCollection<T>
class SortedSet<T> : ISet<T>, IReadOnlyCollection<T>
class LinkedList<T> : ICollection<T>
class Queue<T> : IReadOnlyCollection<T>
    T Dequeue()
    T Peek()
    void Enqueue(T item)
class Stack<T> : IReadOnlyCollection<T>
    T Pop()
    T Peek()
    void Push(T item)
class ConcurrentQueue<T> : IReadOnlyCollection<T>
    void Enqueue(T item)
    bool TryDequeue(T item)
    bool TryPeek(T item)
class ConcurrentStack<T> : IReadOnlyCollection<T>
class ConcurrentBag<T> : IReadOnlyCollection<T>
class Dictionary<K, V> : IDictionary<K, V>, IReadOnlyDictionary<K, V>, IDictionary
    bool TryAdd(K key, V value)
class SortedDictionary<K, V> : IDictionary<K, V>, IReadOnlyDictionary<K, V>
class SortedList<K, V> : IDictionary<K, V>, IReadOnlyDictionary<K, V>
class ReadOnlyDictionary<K, V> : IDictionary<K, V>, IReadOnlyDictionary<K, V>
class ConcurrentDictionary<K, V> : IDictionary<K, V>, IReadOnlyDictionary<K, V>
    V GetOrAdd(K key, V value)
    V GetOrAdd(K key, Func<K, V> create)
    V AddOrUpdate(K key, V value, Func<K, V, V> update)
    V AddOrUpdate(K key, Func<K, V> create, Func<K, V, V> update)
    bool TryAdd(K key, V value)
    bool TryRemove(K key, V value)
struct KeyValuePair<K, V>
    K Key
    V Value
struct Nullable<T>
    T Value
    bool HasValue
    T GetValueOrDefault()
    T GetValueOrDefault(T other)
class Lazy<T>
    T Value
class WeakReference<T>
class ThreadLocal<T>
    T Value
class AsyncLocal<T>
    T Value
class Task
    static Task CompletedTask
    static Task Delay(TimeSpan time)
    static Task Delay(int time)
    static Task<T> FromResult<T>(T value)
    static Task Run(Action action)
    static Task Run(Func<Task> action)
    static Task<T> Run<T>(Func<T> action)
    static Task<T> Run<T>(Func<Task<T>> action)
    static Task WhenAll(IEnumerable<Task> tasks)
    static Task<T[]> WhenAll<T>(IEnumerable<Task<T>> tasks)
    ConfiguredTaskAwaitable ConfigureAwait(bool context)
    TaskAwaiter GetAwaiter()
    void Wait()
class Task<T> : Task
    T Result
    ConfiguredTaskAwaitable<T> ConfigureAwait(bool context)
    TaskAwaiter<T> GetAwaiter()
struct ValueTask
    ConfiguredTaskAwaitable ConfigureAwait(bool context)
    Task AsTask()
    TaskAwaiter GetAwaiter()
struct ValueTask<T>
    T Result
    ConfiguredTaskAwaitable<T> ConfigureAwait(bool context)
    Task<T> AsTask()
    TaskAwaiter<T> GetAwaiter()
struct ConfiguredTaskAwaitable
    TaskAwaiter GetAwaiter()
struct ConfiguredTaskAwaitable<T>
    TaskAwaiter<T> GetAwaiter()
struct TaskAwaiter
    void GetResult()
struct TaskAwaiter<T>
    T GetResult()
class TaskCompletionSource<T>
    Task<T> Task
class Array : IList
    int Length
class String : IEnumerable<char>, IComparable, IComparable<string>, IEquatable<string>
    int Length
    char this[]
    static string Empty
    static string Format(string format, params object[] args)
    static string Join(string separator, params object[] values)
    static string Concat(params object[] values)
    static bool IsNullOrEmpty(string value)
    static bool IsNullOrWhiteSpace(string value)
    static bool Equals(string a, string b)
    static bool Equals(string a, string b, StringComparison comparison)
    static int Compare(string a, string b)
    bool Equals(string other)
    bool Equals(string other, StringComparison comparison)
    bool Contains(string value)
    bool Contains(char value)
    bool Contains(string value, StringComparison comparison)
    bool StartsWith(string value)
    bool StartsWith(char value)
    bool StartsWith(string value, StringComparison comparison)
    bool EndsWith(string value)
    bool EndsWith(char value)
    bool EndsWith(string value, StringComparison comparison)
    int IndexOf(string value)
    int IndexOf(char value)
    int LastIndexOf(string value)
    int LastIndexOf(char value)
    int CompareTo(string other)
    string Substring(int start)
    string Substring(int start, int length)
    string Trim(params char[] characters)
    string TrimStart(params char[] characters)
    string TrimEnd(params char[] characters)
    string ToLower()
    string ToUpper()
    string ToLowerInvariant()
    string ToUpperInvariant()
    string Replace(string from, string to)
    string Replace(char from, char to)
    string Insert(int index, string value)
    string Remove(int start)
    string Remove(int start, int length)
    string PadLeft(int width)
    string PadRight(int width)
    string PadLeft(int width, char with)
    string PadRight(int width, char with)
    string[] Split(params char[] separators)
    char[] ToCharArray()
class StringBuilder
    int Length
    StringBuilder Append(object value)
    StringBuilder AppendLine()
    StringBuilder AppendLine(string value)
    StringBuilder AppendFormat(string format, params object[] args)
    StringBuilder Insert(int index, object value)
    StringBuilder Replace(string from, string to)
    StringBuilder Clear()
class Exception
    string Message
    string StackTrace
    Exception InnerException
class Type : MemberInfo
    string FullName
    Type BaseType
    Assembly Assembly
    PropertyInfo[] GetProperties()
    Type[] GetGenericArguments()
    Type GetGenericTypeDefinition()
    Type[] GetInterfaces()
    Type GetInterface(string name)
    bool IsAssignableFrom(Type other)
    bool IsInstanceOfType(object value)
    bool IsSubclassOf(Type other)
    MethodInfo GetMethod(string name)
    MethodInfo GetMethod(string name, BindingFlags flags)
    MethodInfo GetMethod(Type[] types)
    MethodInfo GetMethod(string name, Type[] types)
    MethodInfo GetMethod(params object[] filter)
    PropertyInfo GetProperty(string name)
    PropertyInfo GetProperty(string name, BindingFlags flags)
    PropertyInfo GetProperty(Type[] types)
    PropertyInfo GetProperty(string name, Type[] types)
    PropertyInfo GetProperty(params object[] filter)
    FieldInfo GetField(string name)
    FieldInfo GetField(string name, BindingFlags flags)
    FieldInfo GetField(Type[] types)
    FieldInfo GetField(string name, Type[] types)
    FieldInfo GetField(params object[] filter)
    ConstructorInfo GetConstructor(string name)
    ConstructorInfo GetConstructor(string name, BindingFlags flags)
    ConstructorInfo GetConstructor(Type[] types)
    ConstructorInfo GetConstructor(string name, Type[] types)
    ConstructorInfo GetConstructor(params object[] filter)
    MethodInfo[] GetMethods(params object[] filter)
    FieldInfo[] GetFields(params object[] filter)
    PropertyInfo[] GetProperties(BindingFlags flags)
    ConstructorInfo[] GetConstructors(params object[] filter)
    MemberInfo[] GetMember(params object[] filter)
    MemberInfo[] GetMembers(params object[] filter)
static class IntrospectionExtensions
    static TypeInfo GetTypeInfo(this Type type)
class TypeInfo : Type
class MemberInfo
    string Name
    Type DeclaringType
class PropertyInfo : MemberInfo
    Type PropertyType
    MethodInfo GetGetMethod(params object[] filter)
    MethodInfo GetSetMethod(params object[] filter)
class FieldInfo : MemberInfo
    Type FieldType
class MethodBase : MemberInfo
    ParameterInfo[] GetParameters()
class MethodInfo : MethodBase
    Type ReturnType
class ConstructorInfo : MethodBase
class ParameterInfo
    string Name
    Type ParameterType
class EventArgs
class FormattableString : IFormattable
interface IServiceProvider
    object GetService(Type type)
interface IServiceCollection : IList<ServiceDescriptor>
class ServiceCollection : IServiceCollection
class ServiceProvider : IServiceProvider, IDisposable
interface IServiceScope : IDisposable
    IServiceProvider ServiceProvider
static class ServiceProviderExtensions
    static T GetService<T>(this IServiceProvider provider)
    static T GetRequiredService<T>(this IServiceProvider provider)
    static IEnumerable<T> GetServices<T>(this IServiceProvider provider)
    static IServiceScope CreateScope(this IServiceProvider provider)
    static ServiceProvider BuildServiceProvider(this IServiceCollection services)
class ValueType
class Expression
    Type Type
class LambdaExpression : Expression
    Expression Body
class Expression<D> : LambdaExpression
static class Convert
    static bool ToBoolean(object value)
    static bool ToBoolean(object value, IFormatProvider provider)
    static byte ToByte(object value)
    static byte ToByte(object value, IFormatProvider provider)
    static sbyte ToSByte(object value)
    static sbyte ToSByte(object value, IFormatProvider provider)
    static char ToChar(object value)
    static char ToChar(object value, IFormatProvider provider)
    static short ToInt16(object value)
    static short ToInt16(object value, IFormatProvider provider)
    static ushort ToUInt16(object value)
    static ushort ToUInt16(object value, IFormatProvider provider)
    static int ToInt32(object value)
    static int ToInt32(object value, IFormatProvider provider)
    static uint ToUInt32(object value)
    static uint ToUInt32(object value, IFormatProvider provider)
    static long ToInt64(object value)
    static long ToInt64(object value, IFormatProvider provider)
    static ulong ToUInt64(object value)
    static ulong ToUInt64(object value, IFormatProvider provider)
    static float ToSingle(object value)
    static float ToSingle(object value, IFormatProvider provider)
    static double ToDouble(object value)
    static double ToDouble(object value, IFormatProvider provider)
    static decimal ToDecimal(object value)
    static decimal ToDecimal(object value, IFormatProvider provider)
    static string ToString(object value)
    static string ToString(object value, IFormatProvider provider)
    static DateTime ToDateTime(object value)
    static DateTime ToDateTime(object value, IFormatProvider provider)
class Stream : IDisposable
class MemoryStream : Stream
    byte[] ToArray()
class FileStream : Stream
class TextReader : IDisposable
    string ReadToEnd()
    string ReadLine()
class StringReader : TextReader
class StreamReader : TextReader
class TextWriter : IDisposable
class StringWriter : TextWriter
class StreamWriter : TextWriter
class CancellationTokenSource : IDisposable
    CancellationToken Token
    void Cancel()
struct CancellationToken
    static CancellationToken None
struct DateTime : IComparable, IComparable<DateTime>, IEquatable<DateTime>, IFormattable
    static DateTime Now
    static DateTime UtcNow
    static DateTime Today
    static DateTime MinValue
    static DateTime MaxValue
    DateTime Date
    TimeSpan TimeOfDay
    int Year
    DateTime AddDays(double value)
    DateTime AddHours(double value)
    DateTime AddMinutes(double value)
    DateTime AddSeconds(double value)
    DateTime AddYears(int value)
    DateTime AddMonths(int value)
    DateTime Add(TimeSpan value)
struct DateTimeOffset : IComparable, IComparable<DateTimeOffset>, IEquatable<DateTimeOffset>, IFormattable
    static DateTimeOffset Now
    static DateTimeOffset UtcNow
    DateTimeOffset Add(TimeSpan value)
struct TimeSpan : IComparable, IComparable<TimeSpan>, IEquatable<TimeSpan>, IFormattable
    static TimeSpan Zero
    static TimeSpan MaxValue
    static TimeSpan MinValue
    static TimeSpan FromSeconds(double value)
    static TimeSpan FromMilliseconds(double value)
    static TimeSpan FromMinutes(double value)
    static TimeSpan FromHours(double value)
    static TimeSpan FromDays(double value)
    static TimeSpan FromTicks(long value)
    TimeSpan Add(TimeSpan value)
    double TotalSeconds
    double TotalMilliseconds
    long Ticks
struct Guid : IComparable, IComparable<Guid>, IEquatable<Guid>, IFormattable
    static Guid Empty
    static Guid NewGuid()
struct DateOnly : IComparable, IComparable<DateOnly>, IEquatable<DateOnly>, IFormattable
struct TimeOnly : IComparable, IComparable<TimeOnly>, IEquatable<TimeOnly>, IFormattable
struct BigInteger : IComparable, IComparable<BigInteger>, IEquatable<BigInteger>, IFormattable
struct Span<T>
struct ReadOnlySpan<T>
struct Memory<T>
struct ReadOnlyMemory<T>
class Enum : IComparable, IFormattable
class CultureInfo : IFormatProvider
    static CultureInfo InvariantCulture
    static CultureInfo CurrentCulture
    static CultureInfo CurrentUICulture
interface IFormatProvider
class Random
static class Enumerable
    static IEnumerable<T> Empty<T>()
    static IEnumerable<int> Range(int start, int count)
    static IEnumerable<T> Repeat<T>(T value, int count)
    static IEnumerable<T> Where<T>(this IEnumerable<T> s, Func<T, bool> f)
    static IEnumerable<T> Where<T>(this IEnumerable<T> s, Func<T, int, bool> f)
    static IEnumerable<R> Select<T, R>(this IEnumerable<T> s, Func<T, R> f)
    static IEnumerable<R> Select<T, R>(this IEnumerable<T> s, Func<T, int, R> f)
    static IEnumerable<R> SelectMany<T, R>(this IEnumerable<T> s, Func<T, IEnumerable<R>> f)
    static IEnumerable<R> SelectMany<T, C, R>(this IEnumerable<T> s, Func<T, IEnumerable<C>> f, Func<T, C, R> g)
    static IOrderedEnumerable<T> OrderBy<T, K>(this IEnumerable<T> s, Func<T, K> f)
    static IOrderedEnumerable<T> OrderByDescending<T, K>(this IEnumerable<T> s, Func<T, K> f)
    static IOrderedEnumerable<T> ThenBy<T, K>(this IOrderedEnumerable<T> s, Func<T, K> f)
    static IOrderedEnumerable<T> ThenByDescending<T, K>(this IOrderedEnumerable<T> s, Func<T, K> f)
    static IEnumerable<IGrouping<K, T>> GroupBy<T, K>(this IEnumerable<T> s, Func<T, K> f)
    static IEnumerable<IGrouping<K, E>> GroupBy<T, K, E>(this IEnumerable<T> s, Func<T, K> f, Func<T, E> g)
    static ILookup<K, T> ToLookup<T, K>(this IEnumerable<T> s, Func<T, K> f)
    static Dictionary<K, T> ToDictionary<T, K>(this IEnumerable<T> s, Func<T, K> f)
    static Dictionary<K, E> ToDictionary<T, K, E>(this IEnumerable<T> s, Func<T, K> f, Func<T, E> g)
    static IEnumerable<T> Skip<T>(this IEnumerable<T> s, int n)
    static IEnumerable<T> Take<T>(this IEnumerable<T> s, int n)
    static IEnumerable<T> SkipWhile<T>(this IEnumerable<T> s, Func<T, bool> f)
    static IEnumerable<T> TakeWhile<T>(this IEnumerable<T> s, Func<T, bool> f)
    static IEnumerable<T> Distinct<T>(this IEnumerable<T> s, IEqualityComparer<T> c = null)
    static IEnumerable<T> Concat<T>(this IEnumerable<T> s, IEnumerable<T> o)
    static IEnumerable<T> Union<T>(this IEnumerable<T> s, IEnumerable<T> o)
    static IEnumerable<T> Except<T>(this IEnumerable<T> s, IEnumerable<T> o)
    static IEnumerable<T> Intersect<T>(this IEnumerable<T> s, IEnumerable<T> o)
    static IEnumerable<T> Append<T>(this IEnumerable<T> s, T item)
    static IEnumerable<T> Prepend<T>(this IEnumerable<T> s, T item)
    static IEnumerable<T> Reverse<T>(this IEnumerable<T> s)
    static IEnumerable<T> DefaultIfEmpty<T>(this IEnumerable<T> s)
    static IEnumerable<T> AsEnumerable<T>(this IEnumerable<T> s)
    static IQueryable<T> AsQueryable<T>(this IEnumerable<T> s)
    static IEnumerable<R> Cast<R>(this IEnumerable s)
    static IEnumerable<R> OfType<R>(this IEnumerable s)
    static IEnumerable<R> Zip<A, B, R>(this IEnumerable<A> s, IEnumerable<B> o, Func<A, B, R> f)
    static List<T> ToList<T>(this IEnumerable<T> s)
    static T[] ToArray<T>(this IEnumerable<T> s)
    static HashSet<T> ToHashSet<T>(this IEnumerable<T> s, IEqualityComparer<T> c = null)
    static T First<T>(this IEnumerable<T> s)
    static T First<T>(this IEnumerable<T> s, Func<T, bool> f)
    static T FirstOrDefault<T>(this IEnumerable<T> s)
    static T FirstOrDefault<T>(this IEnumerable<T> s, Func<T, bool> f)
    static T Last<T>(this IEnumerable<T> s)
    static T Last<T>(this IEnumerable<T> s, Func<T, bool> f)
    static T LastOrDefault<T>(this IEnumerable<T> s)
    static T LastOrDefault<T>(this IEnumerable<T> s, Func<T, bool> f)
    static T Single<T>(this IEnumerable<T> s)
    static T Single<T>(this IEnumerable<T> s, Func<T, bool> f)
    static T SingleOrDefault<T>(this IEnumerable<T> s)
    static T SingleOrDefault<T>(this IEnumerable<T> s, Func<T, bool> f)
    static T ElementAt<T>(this IEnumerable<T> s, int index)
    static T ElementAtOrDefault<T>(this IEnumerable<T> s, int index)
    static bool Any<T>(this IEnumerable<T> s)
    static bool Any<T>(this IEnumerable<T> s, Func<T, bool> f)
    static bool All<T>(this IEnumerable<T> s, Func<T, bool> f)
    static bool Contains<T>(this IEnumerable<T> s, T item)
    static bool SequenceEqual<T>(this IEnumerable<T> s, IEnumerable<T> o)
    static int Count<T>(this IEnumerable<T> s)
    static int Count<T>(this IEnumerable<T> s, Func<T, bool> f)
    static R Max<T, R>(this IEnumerable<T> s, Func<T, R> f)
    static R Min<T, R>(this IEnumerable<T> s, Func<T, R> f)
    static T Max<T>(this IEnumerable<T> s)
    static T Min<T>(this IEnumerable<T> s)
    static T Aggregate<T>(this IEnumerable<T> s, Func<T, T, T> f)
    static A Aggregate<T, A>(this IEnumerable<T> s, A seed, Func<A, T, A> f)
"""
NUMBERS = {
    "byte": "Byte", "sbyte": "SByte", "short": "Int16", "ushort": "UInt16", "int": "Int32", "uint": "UInt32",
    "long": "Int64", "ulong": "UInt64", "float": "Single", "double": "Double", "decimal": "Decimal",
}
_NUMBER = """struct {name} : IComparable, IComparable<{keyword}>, IEquatable<{keyword}>, IFormattable
    static {keyword} MaxValue
    static {keyword} MinValue
    static {keyword} Zero
    static {keyword} One
    static {keyword} NaN
    static {keyword} PositiveInfinity
    static {keyword} NegativeInfinity
    static {keyword} Parse(string text)
    static {keyword} Parse(string text, IFormatProvider provider)
    static bool TryParse(string text, {keyword} value)
    int CompareTo({keyword} other)
"""
_HEAD = re.compile(r"(static )?(class|interface|struct) (\w+)(?:<(.*?)>)?(?: : (.*))?$")
_MEMBER = re.compile(r"(static )?(.+?) (\w+|this\[\])(?:<([^()]*)>)?(?:\((.*)\))?$")
_LABELS = {"class": "Class", "interface": "Interface", "struct": "Struct"}


def _split(text: str) -> List[str]:
    """`K, Func<A, B>` -> ["K", "Func<A, B>"]"""
    parts, depth = [""], 0
    for char in text or "":
        if char == "," and depth == 0:
            parts.append("")
            continue
        depth += (char in "<(") - (char in ">)")
        parts[-1] += char
    return [part.strip() for part in parts if part.strip()]


def _parameters(text: str) -> List[Dict[str, Any]]:
    result = []
    for part in _split(text):
        part, _, default = part.partition(" = ")
        *modifiers, kind, name = re.split(r" (?![^<]*>)", part)
        result.append({
            "name": name, "type": kind, "optional": bool(default), "params": "params" in modifiers,
            "this": "this" in modifiers,
        })
    return result


def _type(name: str, type_params: List[str], bases: List[str], label: str, **more: Any) -> Dict[str, Any]:
    return {
        "fqn": "." + name + (f"`{len(type_params)}" if type_params else ""), "name": name, "outer": None, "namespace": "",
        "bases": bases, "label": label, "line": 0, "name_line": 0, "type_params": {p: [] for p in type_params},
        "partial": False, "static": False, "params": None, "returns": None, **more,
    }


def library_scopes() -> Dict[str, Any]:
    """The facts ``languages/csharp_scopes.py`` would collect from the declarations above."""
    facts: Dict[str, Any] = {"usings": [], "types": [], "functions": [], "bindings": [], "calls": {}}
    numbers = "".join(_NUMBER.format(keyword=keyword, name=name) for keyword, name in NUMBERS.items())
    for line in _DELEGATES:
        match = re.match(r"delegate (\S+) (\w+)(?:<(.*?)>)?\((.*)\)$", line)
        facts["types"].append(_type(
            match[2], _split(match[3]), [], "Delegate", params=_parameters(match[4]), returns=match[1]))
    owner = ""
    for line in filter(None, (_TYPES + numbers).splitlines()):
        if not line.startswith(" "):
            match = _HEAD.match(line)
            facts["types"].append(_type(match[3], _split(match[4]), _split(match[5]), _LABELS[match[2]]))
            owner = facts["types"][-1]["fqn"]
            continue
        match = _MEMBER.match(line.strip())
        if match[5] is None:
            facts["bindings"].append({
                "name": match[3], "type": match[2], "value": None, "start": 0, "end": 0, "field_of": owner})
            continue
        facts["functions"].append({
            "owner": owner, "name": match[3], "line": 0, "constructor": False, "static": bool(match[1]),
            "explicit": None, "abstract": False, "overridable": False, "override": False, "partial": False,
            "type_params": {p: [] for p in _split(match[4])}, "params": _parameters(match[5]), "returns": match[2],
            "start": None, "end": None,
        })
    return facts
