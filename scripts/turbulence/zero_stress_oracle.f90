! Direct driver of the unmodified FLEXPART 11.2 ECMWF reader with prescribed surface stress (#649).
!
! It contains no stress formula. It writes prescribed fluxes as GRIB records behind the synthetic
! prepared analysis, reads that file with gridcheck_ecmwf and readwind_ecmwf, and prints the words
! that ecCodes decodes and the words that the original keeps. ewss and nsss are local to the
! original reader, so only their magnitude sfcstress can be observed.
!
!   case <base.grib> <input> <work dir> <output>     one prescribed flux field
!   genuine <reader dir> <member list> <output dir>  complete prepared analyses, words as binary32
program zero_stress_oracle
  use eccodes
  use par_mod, only: numpf
  use com_mod, only: path, length, ideltas, nxshift, numbnests, nxmaxn, nymaxn, lprecint, ipin, &
    loutrestart, lcw, lcwsum, numthreads, xglobal
  use windfields_mod, only: gridcheck_ecmwf, readwind_ecmwf, wfname, nxmax, nymax, nuvzmax, nwzmax, &
    nx, ny, nxmin1, nymin1, sfcstress, sshf
  implicit none
  integer, parameter :: parameters(3)=[146, 180, 181]
  character(len=1024) :: mode, first, second, third, fourth

  call get_command_argument(1, mode)
  call get_command_argument(2, first)
  call get_command_argument(3, second)
  call get_command_argument(4, third)
  call get_command_argument(5, fourth)
  if (numpf/=1) error stop 'unexpected original configuration'
  numbnests=0; nxmaxn=0; nymaxn=0; ipin=0; loutrestart=-1; lcw=.false.; lcwsum=.false.; numthreads=1
  ideltas=1; nxshift=0
  if (mode=='case') then
    call run_case
  else if (mode=='genuine') then
    call run_genuine
  else
    error stop 'unknown mode'
  endif

contains

  subroutine run_case
    real(kind=4), allocatable :: decoded(:,:,:)
    integer :: unit_out, i, j
    call write_case(trim(first), trim(second), trim(third)//'/case.grib')
    path(3)=trim(third)//'/'; length(3)=len_trim(path(3))
    allocate(wfname(1)); wfname(1)='case.grib'
    call read_original(1, .true.)
    call read_records(trim(third)//'/case.grib', decoded)
    open(newunit=unit_out, file=trim(fourth), status='new', action='write')
    ! i, j from the south-west; decoded eastward, northward, heat flux; original stress, heat flux.
    do j=0,nymin1
      do i=0,nxmin1
        write(unit_out,'(2i3,5(1x,z8.8))') i, j, transfer(decoded(i,j,2),0), transfer(decoded(i,j,3),0), &
          transfer(decoded(i,j,1),0), transfer(sfcstress(i,j,1,1),0), transfer(sshf(i,j,1,1),0)
      enddo
    enddo
    close(unit_out)
  end subroutine

  subroutine run_genuine
    real(kind=4), allocatable :: decoded(:,:,:)
    character(len=10), allocatable :: members(:)
    integer :: unit_in, unit_out, m, count
    path(3)=trim(first)//'/'; length(3)=len_trim(path(3))
    open(newunit=unit_in, file=trim(second), status='old', action='read')
    read(unit_in,*) count
    allocate(members(count), wfname(count))
    do m=1,count
      read(unit_in,*) members(m)
      wfname(m)=members(m)//'/complete.grib'
    enddo
    close(unit_in)
    do m=1,count
      call read_original(m, m==1)
      call read_records(trim(first)//'/'//trim(wfname(m)), decoded)
      open(newunit=unit_out, file=trim(third)//'/'//members(m)//'.f32', status='new', action='write', &
        access='stream', form='unformatted')
      write(unit_out) decoded(:,:,2), decoded(:,:,3), real(sfcstress(0:nxmin1,0:nymin1,1,1), kind=4)
      close(unit_out)
      deallocate(decoded)
    enddo
  end subroutine

  subroutine read_original(member, check_grid)
    integer, intent(in) :: member
    logical, intent(in) :: check_grid
    real, allocatable :: u(:,:,:), v(:,:,:), w(:,:,:)
    if (check_grid) then
      call gridcheck_ecmwf
      if (lprecint .or. xglobal) error stop 'unexpected grid or precipitation layout'
    endif
    allocate(u(0:nxmax-1,0:nymax-1,nuvzmax), v(0:nxmax-1,0:nymax-1,nuvzmax), w(0:nxmax-1,0:nymax-1,nwzmax))
    call readwind_ecmwf(member, 1, u, v, w)
  end subroutine

  ! The flux records as the original decodes them, with the rows from south to north.
  subroutine read_records(file, decoded)
    character(len=*), intent(in) :: file
    real(kind=4), allocatable, intent(out) :: decoded(:,:,:)
    real(kind=4), allocatable :: values(:)
    integer :: unit_in, handle, status, parameter_id, k, j
    integer :: found(3)
    allocate(decoded(0:nxmin1,0:nymin1,3), values(nx*ny))
    found=0
    call codes_open_file(unit_in, file, 'r')
    do
      call codes_new_from_file(unit_in, handle, CODES_PRODUCT_GRIB, status)
      if (status==CODES_END_OF_FILE) exit
      call codes_check(status, 'read_records', file)
      call codes_get(handle, 'paramId', parameter_id)
      do k=1,3
        if (parameter_id/=parameters(k)) cycle
        call codes_get(handle, 'values', values)
        do j=0,nymin1
          decoded(:,j,k)=values(nx*(ny-j-1)+1:nx*(ny-j))
        enddo
        found(k)=found(k)+1
      enddo
      call codes_release(handle)
    enddo
    call codes_close_file(unit_in)
    if (any(found/=1)) error stop 'flux records are not complete'
  end subroutine

  ! packed: GRIB1 simple packing in units of 1e-4, exact. bitmap: the same with 9999 as missing cell.
  ! ieee: GRIB2 with binary32 values.
  subroutine write_case(base, input, output)
    character(len=*), intent(in) :: base, input, output
    character(len=16) :: encoding
    real(kind=8), allocatable :: values(:,:)
    integer :: unit_in, unit_base, unit_out, handle, status, parameter_id, i, j, k, columns, rows
    integer :: grib1, grib2, source
    open(newunit=unit_in, file=input, status='old', action='read')
    read(unit_in,*) encoding, columns, rows
    allocate(values(columns*rows,3))
    do j=0,rows-1
      do i=0,columns-1
        k=columns*(rows-j-1)+i+1
        read(unit_in,*) values(k,2), values(k,3), values(k,1)
      enddo
    enddo
    close(unit_in)
    grib1=-1; grib2=-1
    call codes_open_file(unit_base, base, 'r')
    call codes_open_file(unit_out, output, 'w')
    do
      call codes_new_from_file(unit_base, handle, CODES_PRODUCT_GRIB, status)
      if (status==CODES_END_OF_FILE) exit
      call codes_check(status, 'write_case', base)
      call codes_get(handle, 'paramId', parameter_id)
      if (parameter_id==165) call codes_clone(handle, grib1)
      if (parameter_id==134) call codes_clone(handle, grib2)
      call codes_write(handle, unit_out)
      call codes_release(handle)
    enddo
    call codes_close_file(unit_base)
    if (grib1<0 .or. grib2<0) error stop 'incomplete base analysis'
    do k=1,3
      source=merge(grib2, grib1, encoding=='ieee')
      call codes_clone(source, handle)
      select case (encoding)
      case ('ieee')
        ! In GRIB2 these parameters need the template of an accumulated field.
        call codes_set(handle, 'productDefinitionTemplateNumber', 8)
        call codes_set(handle, 'paramId', parameters(k))
        call codes_set(handle, 'packingType', 'grid_ieee')
      case ('packed', 'bitmap')
        call codes_set(handle, 'indicatorOfParameter', parameters(k))
        call codes_set(handle, 'decimalScaleFactor', 4)
        call codes_set(handle, 'bitsPerValue', 24)
        if (encoding=='bitmap') then
          call codes_set(handle, 'bitmapPresent', 1)
          call codes_set(handle, 'missingValue', 9999)
        endif
      case default
        error stop 'unknown encoding'
      end select
      call codes_set(handle, 'values', values(:,k))
      call codes_write(handle, unit_out)
      call codes_release(handle)
    enddo
    call codes_close_file(unit_out)
  end subroutine
end program
