package audit;
class Owner {
 Pet getPet(String name) { return new Pet(); }
 Pet getPet(Integer id) { return new Pet(); }
 Pet choose(Integer petId) { return getPet(petId); }
 Pet chooseLiteral() { return getPet("cat"); }
}
