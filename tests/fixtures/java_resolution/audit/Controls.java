package audit;
import java.util.List;
import audit.Pet;
class Controls extends Base {
 Repo repo;
 Printer printer;
 final Empty initialized = new Empty();
 Pet plainField() { return repo.load(); }
 Pet explicitField() { return this.repo.load(); }
 Integer implicitInherited() { return getId(); }
 Integer explicitInherited() { return this.getId(); }
 String parameter(Pet param) { return param.getName(); }
 String local() { Pet localPet = new Pet(); return localPet.getName(); }
 String loop(List<Pet> pets) { for (Pet item : pets) { return item.getName(); } return ""; }
 void boxing() { Pet boxed = new Pet(); boxed.setId(1); }
 void boxedVariable() { Integer id = 1; Pet boxed = new Pet(); boxed.setId(id); }
 String invokePrint() { return printer.print(); }
 public String toString() { return new StringBuilder().append("x").toString(); }
 void firstScope() { Alpha shared = new Alpha(); shared.ping(); }
 void secondScope() { Beta shared = new Beta(); shared.ping(); }
 Pet anonymous() { return new Pet() {{ mark("dog"); }}; }
}
